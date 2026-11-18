"""Direct engine acceptance for the PID service's Python and GMP backends."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import closing
from pathlib import Path
import os
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from d0 import Pool
from native_test_paths import BUILD
from pid import Limits
from test_d0_sqlite import Native
from test_hierarchy import literal_hierarchy, native_query
from test_pid_differential import large_cases, make_program


FLAT = Limits(max_depth=0, max_deltas=0)


class ServiceEngineTests(unittest.TestCase):
    def check_python(self, pool, cases):
        for program, horizon, stop, expected in cases:
            with self.subTest(case=program.label, horizon=horizon):
                analysis = pool.analyze(program.pid, program.limits)
                result = analysis.evaluate(program.values, horizon, stop_variable=stop)
                self.assertEqual((result.values, result.steps, result.first_zero,
                                  result.terminated), expected)
                date = analysis.first_zero_until(program.values, horizon, stop)
                self.assertEqual((date.status, date.steps),
                                 ("FOUND" if expected[3] else "UP_TO", expected[1]))

    def check_native(self, native, cases):
        for program, horizon, stop, expected in cases:
            with self.subTest(case=program.label, horizon=horizon):
                identifier = native.request("analyze " + program.request)["id"]
                result = native_query(native, "evaluatel0", identifier,
                                      program.values, horizon, stop)
                self.assertEqual((tuple(result["values"]), result["steps"],
                                  result["first_zero"], result["terminated"]), expected)
                date = native_query(native, "firstzerountil", identifier,
                                    program.values, horizon, stop)
                self.assertEqual((date["status"], date["steps"]),
                                 ("FOUND" if expected[3] else "UP_TO", expected[1]))

    def check_python_support(self, pool, program):
        horizon = 16
        expected = literal_hierarchy(program.rows, program.values, horizon)[0]
        self.assertEqual(pool.analyze(program.pid, program.limits).apply(
            program.values, horizon), expected)

    def check_native_support(self, native, program):
        horizon = 16
        expected = literal_hierarchy(program.rows, program.values, horizon)[0]
        identifier = native.request("analyze " + program.request)["id"]
        result = native_query(native, "applyl0", identifier, program.values, horizon)
        self.assertEqual(tuple(result["values"]), expected)

    def test_python_states_and_root_stop_past_64_bits(self):
        cases = tuple(large_cases())
        self.assertTrue(any(program.pid.bit_length() > 64 for program, *_ in cases))
        self.assertTrue(any(horizon.bit_length() > 64 for _, horizon, *_ in cases))
        self.check_python(Pool(), cases)

    def test_gmp_sqlite_crossed_reload_preserves_states_stop_and_support(self):
        # The support witnesses have distinct maps, so the second teaches facts
        # that were absent in the file written by the first engine.
        python_support = make_program(
            "Python support", (((1,), (), (2,)), ((0,), (), (1,))),
            (2, 3, 5), (16,), FLAT)
        gmp_support = make_program(
            "GMP support", (((2,), (), (0,)), ((1,), (), (2,)), ((0,), (), (3,))),
            (2, 3, 5, 7), (16,), FLAT)
        cases = tuple(large_cases())
        programs = tuple(dict.fromkeys(case[0] for case in cases)) + (python_support,)
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD, prefix="service engine ") as folder, Native() as native:
            path = Path(folder) / "handoff.sqlite"
            owner = Pool()
            self.check_python(owner, cases)
            self.check_python_support(owner, python_support)
            self.assertGreater(owner.stats()["successor_computations"], 0)
            owner.save(path)
            requests = " ".join(program.request for program in programs)
            self.assertEqual(native.request(
                f'loadselectedlearned {len(programs)} {requests} "{path}"'),
                {"loaded": len(programs)})
            before = native.request("stats")["successor_computations"]
            self.check_native_support(native, python_support)
            self.assertEqual(native.request("stats")["successor_computations"], before)
            self.check_native_support(native, gmp_support)
            self.assertGreater(native.request("stats")["successor_computations"], before)
            self.check_native(native, cases)
            self.assertEqual(native.request(f'save "{path}"'), {"saved": True})

            with closing(sqlite3.connect(path)) as con:
                self.assertEqual(con.execute("pragma quick_check").fetchone(), ("ok",))
            requests = [(program.pid, program.limits or Limits())
                        for program in (*programs, gmp_support)]
            restored = Pool().load(path, programs=requests, learned=True)
            self.assertEqual(restored.stats()["analyses"], len(requests))
            before = restored.stats()["successor_computations"]
            self.check_python_support(restored, gmp_support)
            self.assertEqual(restored.stats()["successor_computations"], before)
            self.check_python(restored, cases)

    def test_gmp_confirmed_power_and_stop_survive_a_lost_worker_reply(self):
        program, horizon, stop, expected = tuple(large_cases())[-1]
        with patch.dict(os.environ, PID_TEST_WORKER_REQUEST="power 0 22",
                        PID_TEST_WORKER_BOUNDARY="partial_response"), Native() as native:
            self.assertEqual(native.matrix(((1, 1), (1, 0))), 0)
            identifier = native.request("analyze " + program.request)["id"]
            self.assertEqual(native.request("power 0 21"),
                             {"matrix": [[17711, 10946], [10946, 6765]]})
            first = native_query(native, "evaluatel0", identifier,
                                 program.values, horizon, stop)
            self.assertEqual((tuple(first["values"]), first["steps"],
                              first["first_zero"], first["terminated"]), expected)
            failed = native.request("power 0 22", allow_error=True)
            self.assertIn("ran out of memory", failed["error"])
            self.assertEqual(native.request("power 0 21"),
                             {"matrix": [[17711, 10946], [10946, 6765]]})
            self.assertEqual(native_query(native, "evaluatel0", identifier,
                                          program.values, horizon, stop), first)
            counters = native.request("stats")
            self.assertGreater(counters["power_hits"], 0)
            self.assertEqual(counters["power_misses"], 0)


if __name__ == "__main__":
    unittest.main()
