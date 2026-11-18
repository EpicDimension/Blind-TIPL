"""Persistent C++/GMP conformance against independent integer oracles.

Build first, then run ``python -B 0_PID_system/test_d0_cpp.py -v``.
Set D0_CPP_EXE to validate a different compiler or sanitizer executable.
"""

import json
import os
from pathlib import Path
import random
import subprocess
import unittest

from pid import encode
from test_d0 import (L0_D0, boolean_step, first_zero_oracle, literal,
                     matrix_tuple, matvec, orbit, program_matrix, repeated,
                     sample_programs)


HERE = Path(__file__).resolve().parent


class NativeD0Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        configured = os.environ.get("D0_CPP_EXE")
        candidates = ((Path(configured).resolve(),) if configured else
                      (HERE / "build" / "d0.exe", HERE / "build" / "d0"))
        cls.executable = next((p for p in candidates if p.is_file()), None)
        if cls.executable is None:
            if configured:
                raise FileNotFoundError("D0_CPP_EXE does not exist: " + configured)
            raise unittest.SkipTest("compile build/d0 first, or set D0_CPP_EXE")

    def setUp(self):
        self.process = subprocess.Popen(
            [str(self.executable), "--batch"], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="ascii", bufsize=1)
        self.allowed_errors = False

    def tearDown(self):
        self.process.stdin.close()
        self.process.stdin = None
        output, error = self.process.communicate(timeout=30)
        self.assertEqual(output, "")
        if self.allowed_errors:
            self.assertIn(self.process.returncode, (0, 1), error[-4000:])
        else:
            self.assertEqual(self.process.returncode, 0, error[-4000:])
            self.assertEqual(error, "")

    def request(self, *parts, error=False):
        command = " ".join(map(str, parts))
        self.process.stdin.write(command + "\n")
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        self.assertTrue(line, "native process stopped on " + command[:200])
        result = json.loads(line)
        if error:
            self.allowed_errors = True
            self.assertTrue(result is None or
                            isinstance(result, dict) and "error" in result,
                            (command, result))
        else:
            self.assertIsNotNone(result, command)
            self.assertFalse(isinstance(result, dict) and "error" in result,
                             (command, result))
        return result

    def matrix(self, matrix):
        size = len(matrix)
        return self.request("matrix", size,
                            *(entry for row in matrix for entry in row))

    def apply(self, handle, values, steps):
        return tuple(self.request("apply", handle, steps, len(values), *values)["values"])

    def test_rank_one_factors_and_zero_inputs(self):
        for u, v in (((1, 2, 3, 0), (1, 2, 3, 1)),
                     ((0, 1, 3, 0), (2, 1, 0, 4)),
                     ((0, 1, 3, 0), (2, 0, 0, 4))):
            matrix = tuple(tuple(a*b for b in v) for a in u)
            handle = self.matrix(matrix)["id"]
            values = (2, 3, 5, 7)
            first = matvec(matrix, values)
            factor = sum(a*b for a, b in zip(u, v))
            for steps in (0, 1, 2, 5, 101):
                expected = values if not steps else tuple(x*factor**(steps-1) for x in first)
                self.assertEqual(self.apply(handle, values, steps), expected)
                power = self.request("power", handle, steps)["matrix"]
                self.assertEqual(matvec(power, values), expected)
            if factor <= 1:
                self.assertEqual(self.apply(handle, values, 10**300),
                                 first if factor else (0,)*4)
        handle = self.matrix(((2, 4, 0), (1, 2, 0), (0, 0, 0)))["id"]
        self.assertEqual(self.apply(handle, (0, 0, 9), 10**300), (0, 0, 0))

    def test_pid_compiler_and_literal_execution(self):
        for number, program in sample_programs():
            expected = program_matrix(program)
            info = self.request("cook", number, 0, 0, "-", "-")
            with self.subTest(pid=number):
                self.assertEqual(matrix_tuple(info["matrix"]), expected)
                self.assertEqual(info["width"], len(expected))
                active = [i for i in range(len(expected)) if any(expected[i]) or
                          any(row[i] for row in expected)]
                self.assertEqual(info["active"], active)
                columns = [sum(1 << i for i in range(len(expected))
                               if expected[i][j]) for j in range(len(expected))]
                self.assertEqual(info["support"], columns)
                values = tuple(i * i + 3 for i in range(len(expected)))
                for steps in (0, 1, 2, 5, 13):
                    self.assertEqual(self.apply(info["id"], values, steps),
                                     literal(program, values, steps))

    def test_all_three_variable_binary_matrices(self):
        for bits in range(1 << 9):
            matrix = tuple(tuple((bits >> (3 * i + j)) & 1
                                 for j in range(3)) for i in range(3))
            handle = self.matrix(matrix)["id"]
            for mask in range(8):
                states, prefix_length = orbit(matrix, mask)
                route = self.request("trajectory", handle, mask)
                cycle = states[prefix_length:]
                pivot = cycle.index(min(cycle))
                canonical = cycle[pivot:] + cycle[:pivot]
                with self.subTest(matrix=bits, mask=mask):
                    self.assertEqual(tuple(route["states"]), states)
                    self.assertEqual(tuple(route["prefix"]), states[:prefix_length])
                    self.assertEqual(tuple(route["cycle"]), canonical)
                    self.assertEqual(route["phase"],
                                     canonical.index(states[prefix_length]))
                    for variable in range(3):
                        self.assertEqual(self.request("firstzero", handle,
                                                      mask, variable)["step"],
                                         first_zero_oracle(matrix, mask, variable))
                    for steps in (0, 2, 19, 10**80 + 7):
                        index = (steps if steps < len(states) else
                                 prefix_length +
                                 (steps - prefix_length) % len(cycle))
                        self.assertEqual(self.request("mask", handle, mask, steps)["mask"],
                                         states[index])

    def test_random_exact_products_and_powers(self):
        rng = random.Random(720148)
        for size in range(1, 9):
            for _ in range(8):
                matrix = tuple(tuple(rng.randrange(7) for _ in range(size))
                               for _ in range(size))
                handle = self.matrix(matrix)["id"]
                values = tuple(rng.randrange(30) for _ in range(size))
                for steps in (0, 1, 2, 7, 15):
                    expected = repeated(matrix, values, steps)
                    self.assertEqual(self.apply(handle, values, steps), expected)
                    power = self.request("power", handle, steps)["matrix"]
                    self.assertEqual(matvec(power, values), expected)
                    for j in range(size):
                        basis = tuple(int(i == j) for i in range(size))
                        self.assertEqual(matvec(power, basis),
                                         repeated(matrix, basis, steps))

    def test_cubic_powers_and_four_variable_pid(self):
        cases = (((2, 1, 1), (1, 1, 1), (1, 1, 2)),
                 ((1, 2, 0), (0, 1, 1), (2, 0, 1)),
                 ((0, 0, 2), (3, 0, 0), (0, 5, 0)),
                 ((0, 1, 0), (1, 0, 1), (0, 1, 0)),
                 ((0, 1, 1), (1, 0, 0), (0, 0, 1)),
                 ((1, 2, 3), (2, 4, 6), (0, 1, 1)),
                 ((0, 2, 4), (0, 0, 3), (0, 0, 0)))
        for matrix in cases:
            handle = self.matrix(matrix)["id"]
            for steps in (0, 1, 2, 3, 7, 17, 101):
                power = self.request("power", handle, steps)["matrix"]
                for column in range(3):
                    basis = tuple(int(i == column) for i in range(3))
                    self.assertEqual(matvec(power, basis), repeated(matrix, basis, steps))
        horizon = 10**300
        pairs = horizon*(horizon-1)//2
        handle = self.matrix(((1, 1, 0), (0, 1, 1), (0, 0, 1)))["id"]
        power = self.request("power", handle, horizon)["matrix"]
        self.assertEqual(matrix_tuple(power),
                         ((1, horizon, pairs), (0, 1, horizon), (0, 0, 1)))
        raw = (((3,), (), ()), ((1,), (), (0, 3)), ((3,), (), (1,)),
               ((2,), (), (1, 3)), ((3,), (), (2,)))
        number, mapping = encode(raw)
        values = [0]*4
        for variable, canonical in mapping.items():
            values[canonical] = (2, 3, 5, 7)[variable]
        expected = (2+3*horizon+5*pairs, 3+5*horizon, 5, 0)
        canonical_expected = [0]*4
        for variable, canonical in mapping.items():
            canonical_expected[canonical] = expected[variable]
        handle = self.request("cook", number)["id"]
        self.assertEqual(self.apply(handle, values, horizon), tuple(canonical_expected))

    def test_unipotent_fixed_and_linear_vectors_at_huge_horizon(self):
        handle = self.matrix(((1, 1, 0), (0, 1, 1), (0, 0, 1)))["id"]
        horizon = 1 << 8000
        before = self.request("stats")
        self.assertEqual(self.apply(handle, (7, 0, 0), horizon), (7, 0, 0))
        self.assertEqual(self.apply(handle, (7, 5, 0), horizon), (7+5*horizon, 5, 0))
        after = self.request("stats")
        self.assertEqual(after["matrix_products"], before["matrix_products"])

    def test_crosses_native_integer_and_gmp_boundaries(self):
        for value in (0, 1, 255, 256, 65535, 65536, 2**32 - 1,
                      2**32, 2**64 - 1, 2**64, 2**127 + 133):
            matrix = ((value, value), (value, value))
            info = self.matrix(matrix)
            self.assertEqual(matrix_tuple(info["matrix"]), matrix)
            self.assertEqual(self.apply(info["id"], (value + 1, value), 5),
                             repeated(matrix, (value + 1, value), 5))

    def test_shared_numeric_and_binary_knowledge(self):
        erase = ((0,), (), ())
        first_pid, second_pid = encode((erase,))[0], encode((erase, erase))[0]
        first, second = self.request("cook", first_pid), self.request("cook", second_pid)
        self.assertEqual(first["matrix_id"], second["matrix_id"])
        self.assertEqual(first["support_id"], second["support_id"])
        before = self.request("stats")
        again = self.request("cook", first_pid)
        after = self.request("stats")
        self.assertEqual(again["id"], first["id"])
        self.assertEqual(after["compiles"], before["compiles"])
        self.assertGreater(after["cook_hits"], before["cook_hits"])
        canonical = self.request("cook", 7)
        restricted = self.request("cook", 7, 0, 0, "-", "-")
        self.assertEqual(canonical["width"], 2)
        self.assertEqual(restricted["width"], 3)
        self.assertEqual(matrix_tuple(canonical["matrix"]), ((0, 0), (1, 1)))
        self.assertEqual(matrix_tuple(restricted["matrix"]),
                         ((0, 0, 0), (1, 1, 0), (1, 0, 1)))
        first = self.matrix(((1, 1), (0, 2)))
        second = self.matrix(((3, 4), (0, 7)))
        self.assertNotEqual(first["matrix_id"], second["matrix_id"])
        self.assertEqual(first["support_id"], second["support_id"])
        self.request("trajectory", first["id"], 2)
        before = self.request("stats")
        self.request("trajectory", second["id"], 2)
        after = self.request("stats")
        self.assertEqual(after["successor_computations"],
                         before["successor_computations"])
        self.assertNotEqual(self.apply(first["id"], (2, 3), 7),
                            self.apply(second["id"], (2, 3), 7))

    def test_suffixes_and_powers_are_warm(self):
        matrix = ((0, 0, 0, 0), (1, 0, 0, 0),
                  (0, 1, 0, 0), (0, 0, 1, 1))
        handle = self.matrix(matrix)["id"]
        states, _ = orbit(matrix, 1)
        self.request("trajectory", handle, 1)
        before = self.request("stats")
        for mask in states:
            route = self.request("trajectory", handle, mask)
            self.assertEqual(tuple(route["states"]), orbit(matrix, mask)[0])
        after = self.request("stats")
        self.assertEqual(after["nodes"], before["nodes"])
        self.assertEqual(after["successor_computations"],
                         before["successor_computations"])
        matrix = ((1, 1, 0), (0, 1, 1), (1, 0, 1))
        handle = self.matrix(matrix)["id"]
        expected = repeated(matrix, (2, 3, 7), 71)
        self.assertEqual(self.apply(handle, (2, 3, 7), 71), expected)
        before = self.request("stats")
        for _ in range(4):
            self.assertEqual(self.apply(handle, (2, 3, 7), 71), expected)
        after = self.request("stats")
        self.assertEqual(after["matrix_products"], before["matrix_products"])
        self.assertGreater(after["power_hits"], before["power_hits"])

    def test_huge_horizons_and_dead_coordinates(self):
        handle = self.matrix(((0, 0), (0, 2)))["id"]
        self.assertEqual(self.apply(handle, (8, 3), 0), (8, 3))
        answer = self.request("evaluate", handle, 10**1000, 0, 2, 8, 3)
        self.assertEqual(tuple(answer["values"]), (0, 6))
        self.assertEqual(answer["steps"], 1)
        self.assertEqual(answer["first_zero"], 1)
        self.assertTrue(answer["terminated"])
        self.assertIsNone(self.request("firstzero", handle, 3, 1)["step"])
        self.assertEqual(self.apply(handle, (0, 0), 10**1000), (0, 0))
        matrix = ((0, 0, 1), (1, 0, 0), (0, 1, 0))
        handle = self.matrix(matrix)["id"]
        horizon = 10**200 + 17
        self.assertEqual(self.apply(handle, (2, 5, 9), horizon),
                         repeated(matrix, (2, 5, 9), horizon % 3))
        left = self.matrix(((2, 0), (0, 0)))
        right = self.matrix(((0, 0), (0, 2)))
        self.assertEqual(left["matrix_id"], right["matrix_id"])
        self.assertEqual(self.apply(left["id"], (3, 7), 5), (96, 0))
        self.assertEqual(self.apply(right["id"], (3, 7), 5), (0, 224))
        handle = self.matrix(((2, 0), (0, 1)))["id"]
        self.assertEqual(self.apply(handle, (0, 7), 10**300), (0, 7))
        handle = self.matrix(((0, 0, 0), (0, 1, 1), (0, 0, 1)))["id"]
        horizon = 10**300
        self.assertEqual(self.apply(handle, (9, 0, 3), horizon), (0, 3 * horizon, 3))

    def test_tail_into_three_cycle_has_correct_phase(self):
        matrix = ((0, 0, 0, 0), (1, 0, 0, 1),
                  (0, 1, 0, 0), (0, 0, 1, 0))
        handle = self.matrix(matrix)["id"]
        route = self.request("trajectory", handle, 1)
        self.assertEqual(route["states"], [1, 2, 4, 8])
        self.assertEqual(route["prefix"], [1])
        self.assertEqual(route["cycle"], [2, 4, 8])
        self.assertEqual(route["phase"], 0)
        for mask in (1, 2, 4, 8):
            expected = mask
            for steps in range(16):
                self.assertEqual(self.request("mask", handle, mask, steps)["mask"],
                                 expected)
                expected = boolean_step(matrix, expected)

    def test_zero_row_source_is_retained(self):
        info = self.matrix(((0, 0), (5, 1)))
        self.assertEqual(info["active"], [0, 1])
        self.assertEqual(self.apply(info["id"], (7, 2), 0), (7, 2))
        self.assertEqual(self.apply(info["id"], (7, 2), 1), (0, 37))
        self.assertEqual(self.apply(info["id"], (7, 2), 19), (0, 37))

    def test_errors_do_not_poison_batch(self):
        info = self.matrix(((1, 0), (0, 1)))
        handle = info["id"]
        requests = (("matrix", 1, -1), ("matrix", 2, 1),
                    ("apply", handle, -1, 2, 1, 2),
                    ("apply", handle, 1, 1, 1),
                    ("apply", handle, "1.5", 2, 1, 2),
                    ("trajectory", handle, 4),
                    ("trajectory", handle, -1),
                    ("firstzero", handle, 3, 2),
                    ("firstzero", handle, 3, -1),
                    ("power", 999999999, 2))
        for command in requests:
            self.request(*command, error=True)
            self.assertEqual(self.apply(handle, (3, 7), 4), (3, 7))
        guarded = encode((((0,), (1,), ()),))[0]
        delta = encode((((0, 1), (), ()),))[0]
        conditional = self.request("cook", guarded)
        self.assertEqual(self.apply(conditional["id"], (5, 1), 1), (0, 1))
        self.request("cook", delta, error=True)
        self.assertEqual(self.apply(handle, (3, 7), 4), (3, 7))

    def test_invalid_word_has_a_complete_response(self):
        analysis = self.request("analyze", 2420)
        for command in (("activityfinite", 5), ("supplyfinite", 5, 0),
                        ("deltaprofile", 5), ("activitycycle", 5, 0)):
            with self.subTest(command=command):
                self.assertEqual(self.request(*command, error=True),
                                 {"error": "unknown word"})
                self.assertEqual(self.request("analysis", analysis["id"]), analysis)
        self.assertEqual(self.request("activityfinite", "+-1", error=True),
                         {"error": "expected nonnegative index"})
        self.assertEqual(self.request("activityfinite", 1 << 100, error=True),
                         {"error": "index too large"})


if __name__ == "__main__":
    unittest.main()
