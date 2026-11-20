"""Bounded process failures at the native session's confirmation boundaries."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from d0 import Pool
from native_test_paths import native_executable, native_sanitized
from pid import Call, encode
from test_hierarchy import literal_hierarchy
from test_l0_total_regression import literal
from test_resources import periodic_resource, prepared


BUILD = Path(__file__).resolve().parents[1] / "build"


class NativeRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = native_executable("d0", variable="D0_CPP_EXE")
        cls.console = native_executable("console", variable="D0_CONSOLE_EXE")
        if not cls.native.is_file() or not cls.console.is_file():
            raise unittest.SkipTest("compile d0 and console first")

    def batch(self, commands, *options, fault=None, reply_count=None, recovery_dir=None):
        env = os.environ.copy()
        if fault is not None:
            env["PID_TEST_WORKER_REQUEST"], env["PID_TEST_WORKER_BOUNDARY"] = fault
        if recovery_dir is not None:
            env["PID_WORKER_RECOVERY_DIR"] = str(recovery_dir)
        call = subprocess.run((self.native, *options, "--batch"),
                              input="\n".join(commands), env=env,
                              encoding="utf-8", capture_output=True, timeout=35, check=True)
        self.assertEqual(call.stderr, "")
        replies = tuple(map(json.loads, call.stdout.splitlines()))
        self.assertEqual(len(replies), len(commands) if reply_count is None else reply_count)
        return replies

    def test_evaluation_block_recovers_prefix_and_keeps_stop_exact(self):
        tree = (Call(((0,), (), ()), (((1,), (), (2,)),)),)
        pid, _ = encode(tree)
        horizon = 1 << 96
        failed = f"evaluatel0 0 {horizon} 0 3 4 6 7"
        for boundary in ("before_request", "after_checkpoint", "partial_response"):
            with self.subTest(boundary=boundary):
                capability, parent, first, rejected, lost, recovered, after = self.batch((
                    "applymany 0", f"analyze {pid}", "applymany 4",
                    f"evaluatel0 0 {horizon} 0 3 3 5 7", "hierarchyworkers 2",
                    failed, f"evaluatel0 0 {horizon} 0 3 3 5 7", "stats",
                ), fault=(failed, boundary), reply_count=7)
                self.assertEqual(capability, {"applymany": True})
                self.assertEqual(parent["id"], 0)
                self.assertEqual(rejected, {"error": "expected applyl0 or evaluatel0 in block"})
                self.assertEqual(lost, {"error": "GMP worker ran out of memory"})
                state, steps, first_zero, terminated = literal_hierarchy(tree, (3, 5, 7), 8, 0)
                self.assertEqual(first, dict(values=list(state), steps=steps,
                                             first_zero=first_zero, terminated=terminated))
                self.assertEqual(recovered, first)
                self.assertEqual(after["successor_computations"], 0)

    def test_evaluation_block_reports_missing_rows_and_keeps_limits(self):
        capability, too_many, analysis, first, too_large, last, incomplete = self.batch((
            "applymany 0", "applymany 33", "analyze 7", "applymany 4", "applyl0 0 1 2 3 4",
            "applyl0 0 1 2 " + "0" * (1 << 20), "applyl0 0 1 2 5 2",
        ), reply_count=7)
        self.assertEqual(capability, {"applymany": True})
        self.assertEqual(too_many, {"error": "worker block row limit exceeded"})
        self.assertEqual(analysis["id"], 0)
        self.assertEqual(first, {"values": [0, 7]})
        self.assertEqual(too_large, {"error": "worker block byte limit exceeded"})
        self.assertEqual(last, first)
        self.assertEqual(incomplete, {"error": "incomplete evaluation block"})

    def test_evaluation_block_keeps_adjacent_short_and_large_frames(self):
        horizon = 1 << 96
        magnitudes = tuple((1 << 2500) + index if index % 3 == 1 else index + 1
                           for index in range(32))
        commands = tuple(f"evaluatel0 0 {horizon} 0 2 {amount} 4"
                         for amount in magnitudes)
        analysis, *replies = self.batch(("analyze 7", "applymany 32", *commands),
                                        reply_count=33)
        self.assertEqual(analysis["id"], 0)
        self.assertEqual(replies, [dict(values=[0, amount + 4], steps=1, first_zero=1, terminated=True)
                                   for amount in magnitudes])

    def test_rejected_journal_restores_previous_power_and_discards_unconfirmed_growth(self):
        rejected = "power 0 23"
        matrix, first, failed, after, repeated, stats = self.batch(
            ("matrix 2 1 1 1 0", "power 0 8", rejected, "stats", "power 0 8", "stats"),
            fault=(rejected, "journal_full"))
        self.assertEqual(matrix["id"], 0)
        self.assertEqual(failed, {"error": "GMP recovery journal is full",
                                  "error_kind": "recovery_journal_full"})
        self.assertEqual(after["power_misses"], 0)
        self.assertEqual(repeated, first)
        self.assertEqual((stats["power_hits"], stats["power_misses"]), (1, 0))

    def test_load_establishes_recovery_base_without_journal_budget(self):
        with TemporaryDirectory(dir=BUILD, prefix="recovery-base-load-") as folder:
            database = Path(folder) / "seed.sqlite"
            save, load = f'save "{database}"', f'load "{database}"'
            self.batch(("analyze 7", "applyl0 0 1 2 3 4", save))
            commands = (load, "memoryprofile", "applyl0 0 1 2 5 2", "applyl0 0 1 2 3 4")
            for fault in ((load, "journal_full"), (commands[2], "before_request")):
                with self.subTest(fault=fault):
                    loaded, memory, attempt, recovered = self.batch(commands, fault=fault, recovery_dir=folder)
                    self.assertTrue(loaded["loaded"])
                    self.assertEqual(memory["recovery_journal"], 0)
                    if fault[0] != load:
                        self.assertEqual(attempt, {"error": "GMP worker ran out of memory"})
                    self.assertEqual(recovered, {"values": [0, 7]})
                    self.assertEqual(list(Path(folder).iterdir()), [database])

    def test_memory_profile_counts_activity_without_counting_its_shared_graph_twice(self):
        commands = (
            "analyze 7", "cook 7", "trajectory 0 3", "memoryprofile",
            "activitycycle 0 3", "memoryprofile", "activitysupply 0 3 1",
            " \tmemoryprofile \t", "memoryprofile extra", "memoryprofile",
        )
        profiles = []
        for options in ((), ("--in-process",)):
            with self.subTest(options=options):
                replies = self.batch(commands, *options)
                before, cycle, after = replies[3], replies[5], replies[7]
                self.assertEqual(before["activities"], 0)
                self.assertGreater(cycle["activities"], 0)
                self.assertGreater(after["activities"], cycle["activities"])
                # The first supervised activity can also reserve checkpoint buckets.
                self.assertEqual(after["retained"] - cycle["retained"],
                                 after["activities"] - cycle["activities"])
                self.assertEqual(replies[8], {"error": "extra argument"})
                self.assertEqual(replies[9], after)
                if options:
                    self.assertEqual(cycle["retained"] - before["retained"], cycle["activities"])
                    for label in ("recovery_sqlite", "recovery_journal", "supervisor_ids"):
                        self.assertEqual(after[label], 0)
                else:
                    self.assertGreaterEqual(cycle["retained"] - before["retained"], cycle["activities"])
                profiles.append(after["activities"])
        if len(profiles) == 2:
            self.assertEqual(*profiles)

    def test_memory_profile_counts_a_rejected_stop_projection(self):
        # The refill depends on the clock. The reserve's backwards slice
        # therefore includes the whole word, too wide for a projection.
        raw, initial = periodic_resource((4,))
        initial[1] = 80
        plan, rows, values, labels = prepared(raw, initial)
        stop = labels[1]
        horizon = 128
        expected = literal(rows, values, horizon, stop)
        self.assertEqual((expected.status, expected.steps), ("FOUND", 44))

        vector = " ".join(map(str, (len(values), *values)))
        date = f"firstzerountil 0 {horizon} {stop} {vector}"
        commands = (f"analyze {plan.pid} 0 - - -", *(date,) * 16, "memoryprofile",
                    date, "memoryprofile", date, "memoryprofile")
        _, *replies = self.batch(commands, "--in-process")
        before, answer, after, repeated, warm = replies[16:]
        for result in (*replies[:16], answer, repeated):
            self.assertEqual(result, {"status": expected.status, "steps": expected.steps})
        self.assertGreater(after["retained"], before["retained"])
        self.assertEqual(warm, after)

    def test_service_checkpoint_reanchors_confirmed_learning_near_journal_limit(self):
        with TemporaryDirectory(dir=BUILD, prefix="recovery-base-service-") as folder:
            database = Path(folder) / "service.sqlite"
            checkpoint = f'servicecheckpoint "{database}"'
            first, before, saved, after, second, next_before, next_saved, next_after, usable = self.batch((
                "analyze 7", "memoryprofile", checkpoint, "memoryprofile",
                "analyze 11", "memoryprofile", checkpoint, "memoryprofile", "applyl0 0 1 2 3 4",
            ), fault=(checkpoint, "journal_full"), recovery_dir=folder)
            self.assertEqual(first["id"], 0)
            self.assertEqual(second["id"], 1)
            self.assertTrue(saved["saved"])
            self.assertGreater(before["recovery_journal"], 0)
            self.assertEqual(after["recovery_journal"], 0)
            self.assertTrue(next_saved["saved"])
            self.assertFalse(next_saved["full"])
            self.assertGreater(next_before["recovery_journal"], 0)
            self.assertEqual(next_after["recovery_journal"], 0)
            self.assertEqual(usable, {"values": [0, 7]})
            with closing(sqlite3.connect(database)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM l0_programs").fetchone(), (2,))

    def test_lost_service_reanchor_keeps_prior_base_and_delta(self):
        with TemporaryDirectory(dir=BUILD, prefix="recovery-base-ambiguous-") as folder:
            seed = Path(folder) / "seed.sqlite"
            database = Path(folder) / "service.sqlite"
            self.batch(("analyze 7", f'save "{seed}"'))
            checkpoint = f'servicecheckpoint "{database}"'
            loaded, second, before, ambiguous, after, state = self.batch((
                f'load "{seed}"', "analyze 11", "memoryprofile", checkpoint, "memoryprofile", "applyl0 0 1 2 3 4",
            ), fault=(checkpoint, "after_reanchor"), recovery_dir=folder)
            self.assertTrue(loaded["loaded"])
            self.assertEqual(second["id"], 1)
            self.assertIn("the SQLite save may have committed", ambiguous["error"])
            self.assertGreater(before["recovery_journal"], 0)
            self.assertEqual(after["recovery_journal"], before["recovery_journal"])
            self.assertEqual(state, {"values": [0, 7]})
            with closing(sqlite3.connect(database)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM l0_programs").fetchone(), (2,))

    def test_recovery_preserves_lazy_guard_and_following_public_ids(self):
        commands = (
            "analyze 3", "analysis 0", "stats", "analysis 0", "describe 0",
            "matrix 1 2", "cook 3", "analysis 0", "stats", "analysis 0", "matrix 1 3",
        )
        regular = self.batch(commands)
        recovered = self.batch(commands, fault=("stats", "before_request"))
        self.assertIsNone(regular[1]["parts"][0]["prepared_id"])
        self.assertEqual(regular[4], {"error": "unknown handle"})
        self.assertEqual(regular[5]["id"], 0)
        self.assertEqual(regular[7]["parts"][0]["prepared_id"], regular[6]["id"])
        for command, expected, actual in zip(commands, regular, recovered):
            with self.subTest(command=command):
                if command == "stats":
                    self.assertEqual(actual, {"error": "GMP worker ran out of memory"})
                else:
                    self.assertEqual(actual, expected)

    def test_console_journal_rejection_keeps_prior_selection_usable(self):
        with TemporaryDirectory(dir=BUILD, prefix="journal-rejected-") as folder:
            script = Path(folder) / "batch.txt"
            script.write_text("7\n3 4\n0\n3\n7\n3 4\n0\n", encoding="utf-8")
            env = dict(os.environ, PID_TEST_WORKER_REQUEST="3",
                       PID_TEST_WORKER_BOUNDARY="journal_full")
            result = subprocess.run((self.console, "--batch", script), env=env, encoding="utf-8",
                                    capture_output=True, timeout=35, check=True)
            self.assertEqual(result.stderr.splitlines(), ["GMP recovery journal is full"])
            lines = [line for line in result.stdout.splitlines() if " KB, " not in line]
            self.assertEqual(lines, ["0> 7", "2> 3 4", "0 7", "2> 0", "0> 3",
                                     "0> 7", "2> 3 4", "0 7", "2> 0", "0> "])

    def test_console_batch_keeps_transcript_and_resumes_after_lost_row(self):
        with TemporaryDirectory(dir=BUILD, prefix="oom-block-") as folder:
            directory=Path(folder)
            script=directory/"batch.txt"
            database=directory/"cache.sqlite"
            script.write_text("7\n3 4\n5 2\nignored\n6 0\n(2-3) 4\n0\n", encoding="utf-8")
            env = dict(os.environ, PID_TEST_WORKER_REQUEST="5 2",
                       PID_TEST_WORKER_BOUNDARY="before_checkpoint")
            result = subprocess.run((self.console, "--db", database, "--batch", script),
                                    encoding="utf-8", capture_output=True, env=env, timeout=35, check=True)
            self.assertEqual(result.stderr.splitlines(), ["GMP worker ran out of memory"])
            lines=[line for line in result.stdout.splitlines() if " KB, " not in line]
            self.assertEqual(lines, ["0> 7", "2> 3 4", "0 7", "2> 5 2", "2> ignored",
                                     "2> 6 0", "0 6", "2> (2-3) 4", "(0) 6", "(0) 7", "2> 0", "0> "])
            state=Pool().load(database, programs=[7]).analyze(7).evaluate((6, 0), 8, stop_variable=0)
            self.assertEqual((state.values, state.steps, state.first_zero), ((0, 6), 1, 1))

    def test_console_restored_ram_is_not_reported_as_new_learning(self):
        with TemporaryDirectory(dir=BUILD, prefix="oom-metrics-") as folder:
            script=Path(folder)/"batch.txt"
            script.write_text("7\n3 4\n5 2\n3 4\n0\n", encoding="utf-8")
            env=dict(os.environ, PID_TEST_WORKER_REQUEST="5 2", PID_TEST_WORKER_BOUNDARY="before_request")
            result=subprocess.run((self.console, "--batch", script), encoding="utf-8",
                                  capture_output=True, env=env, timeout=35, check=True)
            self.assertEqual(result.stderr.splitlines(), ["GMP worker ran out of memory"])
            lines=result.stdout.splitlines()
            first, recovered=[i for i, line in enumerate(lines) if line=="0 7"]
            self.assertGreater(first, 0)
            self.assertEqual(lines[recovered+1].split(" KB, ")[0], "0.0000")

    def test_matrix_child_and_stop_survive_a_partial_reply(self):
        tree = (Call(((0,), (), ()), (((1,), (), (2,)),)),)
        pid, _ = encode(tree)
        t = 1 << 96
        values = (3, 5, 7)
        state, steps, first, stopped = literal_hierarchy(tree, values, 8, 0)
        matrix, parent, child, power, before, lost, repeat, next_power, after, counters = self.batch((
            "matrix 2 1 1 1 0", f"analyze {pid}", "child 0 0 0", "power 0 21",
            "evaluatel0 0 8 0 3 3 5 7", "power 0 22", "child 0 0 0",
            "power 0 21", f"evaluatel0 0 {t} 0 3 3 5 7", "stats",
        ), fault=("power 0 22", "partial_response"))
        self.assertEqual(matrix["id"], 0)
        self.assertEqual(parent["id"], 0)
        self.assertEqual(child, repeat)
        self.assertEqual(power, next_power)
        self.assertIn("ran out of memory", lost["error"])
        expected = {"values": list(state), "steps": steps,
                    "first_zero": first, "terminated": stopped}
        self.assertEqual(before, expected)
        self.assertEqual(after, expected)
        self.assertEqual(counters["successor_computations"], 0)
        self.assertEqual(counters["power_misses"], 0)
        self.assertGreater(counters["power_hits"], 0)

    @unittest.skipUnless(os.name == "nt" and not native_sanitized(),
                         "requires a Windows Job memory limit without ASan")
    def test_real_gmp_allocation_failure_under_worker_limit(self):
        # The result alone needs over 96 MiB. Only the worker is limited.
        with patch.dict(os.environ, PID_WORKER_MEMORY_MB="96"):
            matrix, before, failed, after, counters = self.batch((
                "matrix 1 2", "power 0 8", "power 0 950000000", "power 0 8", "stats",
            ), "--unbounded")
        self.assertEqual(matrix["id"], 0)
        self.assertEqual(before, {"matrix": [[256]]})
        self.assertEqual(failed, {"error": "GMP worker ran out of memory"})
        self.assertEqual(after, before)
        self.assertEqual(counters["power_hits"], 1)
        self.assertEqual(counters["power_misses"], 0)

    def test_commit_before_reply_keeps_sqlite_and_does_not_reexecute_save(self):
        with TemporaryDirectory(dir=BUILD, prefix="oom-sqlite-") as folder:
            database = Path(folder) / "snapshot.sqlite"
            commands = ("analyze 7", "evaluatel0 0 8 0 2 3 4", f'save "{database}"',
                        "evaluatel0 0 8 0 2 9 4")
            _, first, interrupted, second = self.batch(
                commands, fault=(commands[2], "after_checkpoint"))
            self.assertIn("ran out of memory", interrupted["error"])
            self.assertIn("the SQLite save may have committed", interrupted["error"])
            self.assertEqual(first["first_zero"], second["first_zero"])
            self.assertEqual(second["values"], [0, 13])
            with closing(sqlite3.connect(database)) as connection:
                self.assertEqual(connection.execute("PRAGMA quick_check").fetchone(), ("ok",))
            plan = Pool().load(database, programs=[7]).analyze(7)
            got = plan.evaluate((3, 4), 8, stop_variable=0)
            self.assertEqual((got.values, got.first_zero, got.terminated), ((0, 7), 1, True))

    def test_console_retains_active_pid_under_injected_gmp_allocation_failure(self):
        for durable in (False, True):
            with self.subTest(durable=durable):
                with TemporaryDirectory(dir=BUILD, prefix="oom-console-") as folder:
                    path = Path(folder)
                    database = path / "caché 测试 🐍.sqlite"
                    script = path / "entrada 测试 🐍.txt"
                    script.write_text("7\n3 4\n5 2\n9 4\n\n", encoding="utf-8")
                    env = dict(os.environ, PID_TEST_WORKER_REQUEST="5 2",
                               PID_TEST_WORKER_BOUNDARY="before_checkpoint")
                    arguments = ("--db", database) if durable else ()
                    result = subprocess.run((self.console, "--batch", script, *arguments),
                                            capture_output=True, text=True, encoding="utf-8",
                                            env=env, cwd=path, timeout=35, check=True)
                    self.assertEqual(result.stderr.splitlines(), ["GMP worker ran out of memory"])
                    self.assertEqual([line for line in result.stdout.splitlines() if line.startswith("0 ")],
                                     ["0 7", "0 13"])
                    if durable:
                        stored = Pool().load(database).analyze(7)
                        self.assertEqual(stored.apply((9, 4)), (0, 13))
                        loaded, state = self.batch((f'loadselectedlearned 1 7 - - - - "{database}"',
                                                    "evaluatel0 0 8 0 2 9 4"))
                        self.assertEqual(loaded, {"loaded": 1})
                        self.assertEqual(state["first_zero"], 1)
                    else:
                        self.assertEqual({name.name for name in path.iterdir()}, {script.name})

    def test_rejected_responses_do_not_publish_handles_or_modify_usable_engine(self):
        with TemporaryDirectory(dir=BUILD, prefix="oom-protocol-") as folder:
            created = Path(folder) / "create.sqlite"
            a, b, c = self.batch(("matrix 1 2", "apply 0 4 1 1", f'save "{created}"'),
                                 "--max-response-bytes", "13")
            self.assertEqual(a, {"error": "response byte limit exceeded"})
            self.assertEqual(b, {"error": "unknown handle"})
            self.assertEqual(c, {"error": "response byte limit exceeded"})
            self.assertFalse(created.exists())
            pool = Pool()
            pool.analyze(7)
            pool.save(created)
            rejected, unused, accepted = self.batch((f'load "{created}"',
                                                     "applyl0 0 1 2 3 4",
                                                     f'loadselected 1 7 - - - - "{created}"'),
                                                     "--max-response-bytes", "16")
            self.assertEqual(rejected, {"error": "response byte limit exceeded"})
            self.assertEqual(unused, {"error": "unknown analysis"})
            self.assertEqual(accepted, {"loaded": 1})

    def test_activity_mask_is_not_limited_as_a_quantity(self):
        *_, activity = self.batch(("analyze 2581", "maskl0 0 1 1", "activitycycle 0 1"),
                                  "--max-bits", "1")
        self.assertEqual(activity, {"activity": 3})

    def test_wal_reader_keeps_snapshot_through_console_worker_failure(self):
        from d0_sqlite import SqliteWindow

        if not SqliteWindow.wal_full_available():
            # The main SQLite suite exercises the reader/writer contract on
            # corrected builds. DELETE is covered by the unconditional tests.
            return
        with TemporaryDirectory(dir=BUILD, prefix="oom-wal-") as folder:
            database = Path(folder) / "snapshot.sqlite"
            script = Path(folder) / "range.txt"
            script.write_text("7\n3 4\n5 2\n9 0\n\n", encoding="utf-8")
            pool = Pool()
            pool.analyze(7)
            pool.save(database)
            with closing(sqlite3.connect(database, isolation_level=None)) as reader:
                self.assertEqual(reader.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
                reader.execute("BEGIN")
                before, = reader.execute("SELECT count(*) FROM d0_entries").fetchone()
                env = dict(os.environ, PID_TEST_WORKER_REQUEST="5 2",
                           PID_TEST_WORKER_BOUNDARY="after_checkpoint")
                result = subprocess.run((self.console, "--db", database, "--batch", script),
                                        encoding="utf-8", capture_output=True,
                                        env=env, timeout=35, check=True)
                self.assertEqual(result.stderr.splitlines(), ["GMP worker ran out of memory"])
                self.assertEqual([line for line in result.stdout.splitlines() if line.startswith("0 ")],
                                 ["0 7", "0 9"])
                self.assertEqual(reader.execute("SELECT count(*) FROM d0_entries").fetchone(), (before,))
                with closing(sqlite3.connect(database)) as fresh:
                    self.assertGreater(fresh.execute("SELECT count(*) FROM d0_entries").fetchone()[0], before)
                    self.assertEqual(fresh.execute("PRAGMA quick_check").fetchone(), ("ok",))
                reader.commit()
            result = Pool().load(database, programs=[7]).analyze(7).evaluate((9, 0), 8, stop_variable=0)
            self.assertEqual((result.values, result.steps, result.first_zero), ((0, 9), 1, 1))


if __name__ == "__main__":
    unittest.main()
