"""Confirm incremental service persistence through the existing SQLite format."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import closing, nullcontext, redirect_stderr
import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from compiler.backends import CacheDataRejected, EvaluationError, GmpEvaluator, WorkerExited, WorkerMemoryError
from d0 import Pool
from native_test_paths import BUILD, native_executable, native_timeout
from pid import Limits, encode
from pid_service import execution
from pid_service.cache import CacheCatalog


class ServiceCheckpointProtocolTests(unittest.TestCase):
    bundle = {"entry": "main.xd", "files": {
        "main.xd": "program $move(x,y) {0=[x,y] (x||y)}\n$move(3,4)\n",
    }, "optimize": False}

    def test_startup_failure_is_logged_as_infrastructure_and_has_no_client_path(self):
        with TemporaryDirectory() as folder:
            executable = Path(folder)/"missing-d0"
            secret = Path(folder)/"private-checkpoint.sqlite"
            engine = execution.CachedGmpEvaluator(executable, checkpoint=secret)
            for failure in (OSError, RuntimeError, EvaluationError):
                with self.subTest(failure=failure):
                    with (patch.object(GmpEvaluator, "_start", side_effect=failure(f"unable to open {secret}")),
                          self.assertLogs() as logs):
                        answer = execution.run_bundle(self.bundle, engine)
                    self.assertEqual(answer, {"returncode": 2, "reason": "worker_lost", "stdout": "",
                                              "stderr": "pid-service: worker unavailable\n"})
                    self.assertIn(str(secret), "\n".join(logs.output))
                    self.assertIsNone(engine._process)

    def test_script_failure_still_has_bundle_location(self):
        bundle = {"entry": "main.xd", "files": {"main.xd": "17\n$missing(1)\n"}, "optimize": False}
        answer = execution.run_bundle(bundle, execution.PythonEvaluator())
        self.assertEqual(answer["reason"], "script")
        self.assertIn("main.xd:2", answer["stderr"])

    def test_rejected_seed_is_not_rematerialized_before_checkpoint_on_restart(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            checkpoint = base/"worker.sqlite"
            seed = base/"source.sqlite"
            other = base/"replacement.sqlite"
            pool = Pool()
            pool.analyze(7)
            pool.save(seed)
            pool.analyze(1)
            pool.save(other)
            catalog = CacheCatalog(base/"catalog", max_bytes=1 << 20)
            rejected, changed = catalog.publish(seed), catalog.publish(other)
            content = catalog.artifact_path(rejected).read_bytes()
            # The process that installs a seed may leave before any job
            # evaluates it. The next process still has to recognize its bytes.
            installer = execution.CachedGmpEvaluator("unused", checkpoint=checkpoint,
                                                    cache_catalog=catalog.root, seed=rejected)
            with execution.own_checkpoint(checkpoint):
                installer._restore_seed()
            for _ in range(2):
                evaluator = execution.CachedGmpEvaluator("unused", checkpoint=checkpoint,
                                                        cache_catalog=catalog.root, seed=rejected)
                with (execution.own_checkpoint(checkpoint), patch.object(GmpEvaluator, "_start"),
                      patch.object(evaluator, "_database", side_effect=CacheDataRejected("invalid fact")),
                      self.assertLogs()):
                    evaluator._restore_seed()
                    evaluator._start()
                self.assertFalse(checkpoint.exists())
            quarantine, = base.glob(checkpoint.name+".corrupt-*")
            self.assertEqual((quarantine/checkpoint.name).read_bytes(), content)

            evaluator = execution.CachedGmpEvaluator("unused", checkpoint=checkpoint,
                                                    cache_catalog=catalog.root, seed=changed)
            with (execution.own_checkpoint(checkpoint), patch.object(GmpEvaluator, "_start"),
                  patch.object(evaluator, "_database") as load):
                evaluator._restore_seed()
                evaluator._start()
            load.assert_called_once_with("load")
            self.assertEqual(checkpoint.read_bytes(), catalog.artifact_path(changed).read_bytes())

            unrelated = base/"unrelated.sqlite"
            unrelated_content = catalog.artifact_path(changed).read_bytes()
            unrelated.write_bytes(unrelated_content)
            evaluator = execution.CachedGmpEvaluator("unused", checkpoint=unrelated,
                                                    cache_catalog=catalog.root, seed=rejected)
            with (execution.own_checkpoint(unrelated), patch.object(GmpEvaluator, "_start"),
                  patch.object(evaluator, "_database", side_effect=CacheDataRejected("invalid fact")),
                  self.assertLogs()):
                evaluator._restore_seed()
                evaluator._start()
            quarantine, = base.glob(unrelated.name+".corrupt-*")
            self.assertEqual((quarantine/unrelated.name).read_bytes(), unrelated_content)
            self.assertFalse((quarantine/"rejected-seed").exists())

    def test_old_native_binary_uses_full_save(self):
        evaluator = execution.CachedGmpEvaluator("legacy", checkpoint=Path("cache.sqlite"))
        evaluator._process = object()
        evaluator._database = Mock(side_effect=(
            EvaluationError("GMP (servicecheckpoint): unknown operation"),
            {"saved": True}, {"saved": True},
        ))
        self.assertEqual(evaluator.save(), {"saved": True})
        self.assertEqual(evaluator.save(), {"saved": True})
        self.assertEqual([call.args for call in evaluator._database.call_args_list],
                         [("servicecheckpoint",), ("save",), ("save",)])

    def test_private_flush_retries_failed_commit_and_resets_dirty_on_success(self):
        stdin = SimpleNamespace(buffer=io.BytesIO(b'{}\n{"checkpoint":true}\n{"checkpoint":true}\n'))
        stdout = SimpleNamespace(buffer=io.BytesIO())
        evaluator = Mock()
        evaluator._process = object()
        evaluator._may_checkpoint = True
        evaluator.save.side_effect = (RuntimeError("locked"), {"saved": True})
        args = SimpleNamespace(checkpoint=Path("cache.sqlite"), checkpoint_every=16, work_dir=None)
        def evaluate(*args, **kwargs):
            evaluator._checkpoint_used = True
            return {"returncode": 0}

        with (patch.object(execution.sys, "stdin", stdin), patch.object(execution.sys, "stdout", stdout),
              patch.object(execution, "run_bundle", side_effect=evaluate), self.assertLogs()):
            execution._serve_slot(evaluator, args)
        self.assertEqual([json.loads(row) for row in stdout.buffer.getvalue().splitlines()],
                         [{"returncode": 0}, {"checkpoint": False}, {"checkpoint": True}])
        self.assertEqual(evaluator.save.call_count, 2)

    def test_worker_and_local_oom_classification(self):
        bundle = {"entry": "main.xd", "files": {"main.xd": "17\n"}, "optimize": False}
        for error, reason in ((WorkerMemoryError("worker OOM"), "oom"),
                              (MemoryError(), "oom"),
                              (WorkerExited("journal full"), "worker_lost"),
                              (EvaluationError("invalid program"), "script")):
            diagnostics = self.assertLogs() if isinstance(error, (WorkerMemoryError, WorkerExited)) else nullcontext()
            with (self.subTest(error=error), patch.object(execution, "run_script", side_effect=error) as run,
                  diagnostics):
                result = execution.run_bundle(bundle, Mock())
                self.assertEqual((result["returncode"], result["reason"]), (2, reason))
                run.assert_called_once()

    def test_oom_while_staging_bundle_is_reported(self):
        with patch.object(execution, "validate_bundle", side_effect=MemoryError):
            self.assertEqual(execution.run_bundle({}, Mock())["reason"], "oom")

    def test_slot_oom_before_framing_does_not_replay_the_job(self):
        for operation in ('loads', 'encode'):
            with self.subTest(operation=operation):
                stdin = SimpleNamespace(buffer=io.BytesIO(b'{}\n{}\n'))
                stdout = SimpleNamespace(buffer=io.BytesIO())
                args = SimpleNamespace(checkpoint=None, work_dir=None)
                evaluator = Mock()
                target = execution.json if operation == 'loads' else execution
                fallback = {} if operation == 'loads' else b'{"returncode":0}'
                with (patch.object(execution.sys, 'stdin', stdin),
                      patch.object(execution.sys, 'stdout', stdout),
                      patch.object(execution, 'run_bundle', return_value={'returncode': 0}) as run,
                      patch.object(target, operation, side_effect=(MemoryError(), fallback))):
                    execution._serve_slot(evaluator, args)

                failed, succeeded = map(json.loads, stdout.buffer.getvalue().splitlines())
                self.assertEqual((failed['reason'], failed['returncode'], succeeded['returncode']), ('oom', 2, 0))
                self.assertEqual(run.call_count, 1 if operation == 'loads' else 2)
                evaluator.close.assert_called_once()

    def test_slot_keeps_serving_after_worker_loss_and_checkpoint_loss(self):
        stdin = SimpleNamespace(buffer=io.BytesIO(b'{}\n{}\n{"checkpoint":true}\n{}\n'))
        stdout = SimpleNamespace(buffer=io.BytesIO())
        evaluator = Mock()
        evaluator._may_checkpoint = True
        evaluator.save.side_effect = (WorkerExited("journal full"), {"saved": True})
        args = SimpleNamespace(checkpoint=Path("cache.sqlite"), checkpoint_every=1, work_dir=None)
        lost = {"returncode": 2, "reason": "worker_lost"}
        succeeded = {"returncode": 0}
        replies = iter((lost, succeeded, succeeded))

        def evaluate(*args, **kwargs):
            answer = next(replies)
            evaluator._process = None if answer is lost else object()
            evaluator._checkpoint_used = answer is succeeded
            return answer

        with (patch.object(execution.sys, "stdin", stdin), patch.object(execution.sys, "stdout", stdout),
              patch.object(execution, "run_bundle", side_effect=evaluate) as run,
              self.assertLogs()):
            execution._serve_slot(evaluator, args)
        self.assertEqual([json.loads(row) for row in stdout.buffer.getvalue().splitlines()],
                         [lost, succeeded, {"checkpoint": True}, succeeded])
        self.assertEqual(run.call_count, 3)
        self.assertEqual(evaluator.save.call_count, 2)

    def test_slot_does_not_save_for_an_invalid_script_or_failed_start(self):
        engine = execution.CachedGmpEvaluator("unused", checkpoint=Path("cache.sqlite"))
        invalid = {"entry": "main.xd", "files": {"main.xd": "$missing(1)\n"}, "optimize": False}
        payloads = invalid, self.bundle, {"checkpoint": True}
        stdin = SimpleNamespace(buffer=io.BytesIO(b"".join(execution.encode(row)+b"\n" for row in payloads)))
        stdout = SimpleNamespace(buffer=io.BytesIO())
        args = SimpleNamespace(checkpoint=engine.checkpoint, checkpoint_every=1, work_dir=None)
        with (patch.object(execution.sys, "stdin", stdin), patch.object(execution.sys, "stdout", stdout),
              patch.object(GmpEvaluator, "_start", side_effect=OSError("private path")),
              patch.object(engine, "save") as save, self.assertLogs()):
            execution._serve_slot(engine, args)
        script, start, checkpoint = map(json.loads, stdout.buffer.getvalue().splitlines())
        self.assertEqual((script["reason"], start["reason"], checkpoint), ("script", "worker_lost",
                                                                            {"checkpoint": True}))
        save.assert_not_called()

    def test_seed_requires_checkpoint(self):
        output = io.StringIO()
        with redirect_stderr(output), self.assertRaises(SystemExit) as error:
            execution.main(["--parent", "1", "--ipc-timeout", "2", "--checkpoint-every", "1", "--seed", "abc"])
        self.assertEqual(error.exception.code, 2)
        self.assertIn("--seed requires --checkpoint", output.getvalue())


class NativeServiceCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.gmp = native_executable("d0", variable="D0_CPP_EXE", require_override=True)
        if not self.gmp.is_file():
            self.skipTest("build d0 or set D0_CPP_EXE")
        BUILD.mkdir(exist_ok=True)
        folder = TemporaryDirectory(dir=BUILD, prefix="service-checkpoint-")
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "cache.sqlite"
        self.guard = encode((((0,), (1,), (2,)),))[0]

    def evaluator(self):
        return closing(execution.CachedGmpEvaluator(self.gmp, checkpoint=self.path, timeout=native_timeout(6)))

    def assert_restore(self, programs):
        restored = Pool().load(self.path, programs=programs)
        for pid in programs:
            self.assertIn((pid, Limits()), restored._analyses)
        result = restored.analyze(7).evaluate((3, 4), 1 << 96, stop_variable=0)
        self.assertEqual((result.values, result.first_zero, result.terminated), ((0, 7), 1, True))

    def test_memory_profile_preserves_prepared_state_and_checkpoint(self):
        with self.evaluator() as engine:
            self.assertEqual(engine.apply(self.guard, (9, 1, 0)), (0, 1, 9))
            engine.save()
            before = engine._request(engine._process, "stats", "stats")
            profile = engine._request(engine._process, "memoryprofile", "memoryprofile")
            self.assertGreater(profile["instruction_rows"], 0)
            self.assertGreater(profile["retained"], profile["instruction_rows"])
            self.assertGreater(profile["recovery_sqlite"], 0)
            self.assertGreater(profile["recovery_journal"], 0)
            self.assertEqual(engine._request(engine._process, "stats", "stats"), before)
            self.assertFalse(engine.save()["saved"])
        self.assert_restore([self.guard])

    def test_noop_skips_writer_lock_and_new_facts_use_incremental_save(self):
        with self.evaluator() as engine:
            self.assertEqual(engine.apply(7, (3, 4)), (0, 7))
            self.assertTrue(engine.save()["full"])
            with closing(sqlite3.connect(self.path)) as db:
                db.execute("BEGIN IMMEDIATE")
                self.assertEqual(engine.apply(7, (9, 4)), (0, 13))
                self.assertEqual(engine.save(), {"saved": False, "full": False, "bytes": 0})
                db.rollback()
            self.assertEqual(engine.apply(self.guard, (9, 1, 0)), (0, 1, 9))
            reply = engine.save()
            self.assertTrue(reply["saved"])
            self.assertFalse(reply["full"])
            self.assertGreater(reply["bytes"], 0)
            self.assertFalse(engine.save()["saved"])
        self.assert_restore([7, self.guard])

    def test_clean_full_load_skips_first_checkpoint_on_same_file(self):
        with self.evaluator() as engine:
            self.assertEqual(engine.apply(7, (3, 4)), (0, 7))
            self.assertTrue(engine.save()["full"])
        before = self.path.read_bytes()

        with self.evaluator() as engine, closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(engine.apply(7, (9, 4)), (0, 13))
            db.execute("BEGIN IMMEDIATE")
            self.assertEqual(engine.save(), {"saved": False, "full": False, "bytes": 0})
            db.rollback()
        self.assertEqual(self.path.read_bytes(), before)
        self.assert_restore([7])

    def test_clean_load_anchors_the_python_ledger_proof_prefix(self):
        from test_l0_generic_sqlite import L0, seed_proof_roots

        seed, programs = seed_proof_roots(self.path)
        proof_count = len(seed._l0_ledger.proofs)
        self.assertGreater(proof_count, 0)
        before = self.path.read_bytes()

        with self.evaluator() as engine:
            engine._start()
            with closing(sqlite3.connect(self.path)) as db:
                db.execute("BEGIN IMMEDIATE")
                self.assertEqual(engine.save(), {"saved": False, "full": False, "bytes": 0})
                db.rollback()
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(engine.apply(7, (9, 4)), (0, 13))
            reply = engine.save()
            self.assertTrue(reply["saved"])
            self.assertFalse(reply["full"])
            self.assertGreater(reply["bytes"], 0)

        restored = Pool().load(self.path)
        self.assertEqual(len(restored._l0_ledger.proofs), proof_count)
        self.assertIn((7, Limits()), restored._analyses)
        self.assertEqual(restored.analyze(7).apply((9, 4)), (0, 13))
        for pid in programs:
            self.assertIn((pid, L0), restored._analyses)

    def test_first_checkpoint_after_full_load_writes_new_facts_only(self):
        pool = Pool()
        pool.analyze(7).apply((3, 4))
        pool.save(self.path)

        with self.evaluator() as engine:
            self.assertEqual(engine.apply(self.guard, (9, 1, 0)), (0, 1, 9))
            reply = engine.save()
            self.assertTrue(reply["saved"])
            self.assertFalse(reply["full"])
            self.assertGreater(reply["bytes"], 0)
        self.assert_restore([7, self.guard])

    def test_retry_after_incremental_failure_and_rebase_replaced_file(self):
        with self.evaluator() as engine:
            engine.apply(7, (3, 4))
            engine.save()
            engine.apply(self.guard, (9, 1, 0))
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("CREATE TRIGGER abort_cache BEFORE INSERT ON l0_programs "
                           "BEGIN SELECT RAISE(ABORT,'transient checkpoint failure'); END")
            with self.assertRaisesRegex(EvaluationError, "transient checkpoint failure"):
                engine.save()
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("DROP TRIGGER abort_cache")
            self.assertFalse(engine.save()["full"])
            self.assert_restore([7, self.guard])

            other = self.path.with_name("replacement.sqlite")
            pool = Pool()
            pool.analyze(1)
            pool.save(other)
            other.replace(self.path)
            self.assertTrue(engine.save()["full"])
        self.assert_restore([1, 7, self.guard])

    def test_exited_checkpoint_clears_process_for_next_job(self):
        with self.evaluator() as engine:
            self.assertEqual(engine.apply(7, (3, 4)), (0, 7))
            self.assertTrue(engine.save()["saved"])
            content = self.path.read_bytes()
            process = engine._process
            process.kill()
            process.wait(timeout=native_timeout(5))
            with self.assertRaises(WorkerExited):
                engine.save()
            self.assertIsNone(engine._process)
            self.assertEqual(engine._analyses, {})
            self.assertEqual(self.path.read_bytes(), content)
            self.assertEqual(engine.apply(7, (9, 4)), (0, 13))
            self.assertIsNot(engine._process, process)

    def test_lost_reply_does_not_replay_evaluation(self):
        bundle = {"entry": "main.xd", "files": {
            "main.xd": "program $move(x,y) {0=[x,y] (x||y)}\n$move(9,4)\n",
        }, "optimize": False}
        with self.evaluator() as engine:
            self.assertEqual(engine.apply(7, (3, 4)), (0, 7))
            self.assertTrue(engine.save()["saved"])
            content = self.path.read_bytes()
            previous = engine._process
            read_binary = engine._read_binary_state

            def discard_result(*args):
                self.assertEqual(read_binary(*args), (0, 13))
                raise WorkerExited("journal full")

            with patch.object(engine, "_read_binary_state", side_effect=discard_result) as read:
                result = execution.run_bundle(bundle, engine)
                read.assert_called_once()
            self.assertEqual(result["reason"], "worker_lost")
            self.assertIsNone(engine._process)
            self.assertEqual(self.path.read_bytes(), content)
            self.assertEqual(execution.run_bundle(bundle, engine)["stdout"], "0 13\n")
            self.assertIsNot(engine._process, previous)

    def test_failed_startup_load_can_continue_cold_and_keep_checkpoint(self):
        with self.evaluator() as engine:
            self.assertEqual(engine.apply(7, (3, 4)), (0, 7))
            self.assertTrue(engine.save()["saved"])
        content = self.path.read_bytes()
        with self.evaluator() as engine:
            request = engine._request

            def fail_load(process, command, operation):
                if operation == "load":
                    raise WorkerExited("journal full")
                return request(process, command, operation)

            with patch.object(engine, "_request", side_effect=fail_load) as calls, self.assertLogs():
                self.assertEqual(engine.apply(7, (9, 4)), (0, 13))
                self.assertEqual(engine.apply(7, (10, 2)), (0, 12))
                self.assertIsNone(engine.save())
            self.assertEqual(sum(call.args[2] == "load" for call in calls.call_args_list), 1)
            self.assertEqual(self.path.read_bytes(), content)
        with self.evaluator() as engine:
            self.assertEqual(engine.apply(7, (2, 5)), (0, 7))

    def test_oom_falls_back_to_snapshot_with_confirmed_pending_facts(self):
        with (patch.dict("os.environ", PID_TEST_WORKER_REQUEST="applyl0 0 1 2 5 2",
                         PID_TEST_WORKER_BOUNDARY="before_checkpoint"), self.evaluator() as engine):
            engine.apply(7, (3, 4))
            engine.save()
            self.assertEqual(engine.apply(self.guard, (9, 1, 0)), (0, 1, 9))
            with self.assertRaises(WorkerMemoryError):
                engine.apply(7, (5, 2))
            self.assertTrue(engine.save()["full"])
            self.assertEqual(engine.apply(7, (9, 4)), (0, 13))
        self.assert_restore([7, self.guard])


if __name__ == "__main__":
    unittest.main()
