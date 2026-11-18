"""Check quotient-grammar census against independent decoded PID samples."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from itertools import product
import random
import unittest
from unittest.mock import patch

from census_d0 import count_unconditional
from pid import Call, Limits, decode, encode


def literal_count(start, stop, limits=None):
    result = 0
    for number in range(start, stop):
        program = decode(number, limits=limits)
        result += all(not isinstance(row, Call) and
                      len(row[0]) == 1 and not row[1] for row in program)
    return result


class UnconditionalCensusTests(unittest.TestCase):
    def assert_count(self, start, stop, limits=None):
        expected = literal_count(start, stop, limits)
        result = count_unconditional(start, stop, limits)
        self.assertEqual(result["total"], stop-start)
        self.assertEqual(result["covered"], expected)
        self.assertEqual(result["d0_unconditional"], expected)
        self.assertEqual(result["other"], stop-start-expected)
        return result

    def test_all_small_limit_combinations(self):
        for depth, deltas, variables, children in product(
                (None, 0, 1), (None, 0, 1), (None, 1, 2, 3, 4), (None, 0, 1)):
            limits = Limits(depth, deltas, variables, children)
            stop = 65 if variables == 1 else 513
            with self.subTest(limits=limits):
                self.assert_count(1, stop, limits)

    def test_small_historical_l0_fixture(self):
        limits = Limits(max_depth=0)
        result = self.assert_count(1, 2**16, limits)
        self.assertEqual(result["covered"], 383)

    def test_historical_l0_32_bit_fixtures(self):
        # Documented in Final's test_census.py / CENSUS_32BIT.md.  Historical
        # modules are not imported or executed by this test.
        whole = count_unconditional(limits=Limits(max_depth=0))
        self.assertEqual(whole["total"], 4294967295)
        self.assertEqual(whole["covered"], 804828)
        last = count_unconditional(2**32-2**24, 2**32, Limits(max_depth=0))
        self.assertEqual(last["covered"], 1986)

    def test_namespace_radices_and_pid_collision(self):
        namespaces = ((Limits(), 22), (Limits(max_depth=0), 18),
                      (Limits(max_deltas=0), 13),
                      (Limits(max_depth=0, max_deltas=0), 9))
        for limits, radix in namespaces:
            self.assertEqual(count_unconditional(1, 99, limits)["alphabet_size"], radix)
        # PID 10 selects a delta in canonical L0, but selects a simple second
        # row in restricted L0-D0.  The namespace is part of the census.
        self.assert_count(7, 11, Limits(max_depth=0))
        self.assert_count(7, 11, Limits(max_depth=0, max_deltas=0))

    def test_boundaries_and_singletons(self):
        namespaces = (Limits(), Limits(max_depth=0), Limits(max_deltas=0),
                      Limits(max_depth=0, max_deltas=0),
                      Limits(max_variables=2),
                      Limits(max_depth=0, max_deltas=0, max_variables=2),
                      Limits(max_depth=1, max_children=1, max_variables=3))
        for limits in namespaces:
            for center in (1, 9, 13, 18, 22, 343, 2**16, 2**32, 2**64):
                with self.subTest(limits=limits, center=center):
                    self.assert_count(max(1, center-17), center+19, limits)
            for number in (1, 2, 3, 7, 9, 13, 18, 22, 343, 65535, 2**64-1):
                with self.subTest(limits=limits, pid=number):
                    self.assert_count(number, number+1, limits)

    def test_narrow_64_bit_and_larger_windows_with_known_hits(self):
        rng = random.Random(127433)
        namespaces = (Limits(), Limits(max_depth=0, max_deltas=0),
                      Limits(max_variables=2),
                      Limits(max_depth=0, max_deltas=0, max_variables=2),
                      Limits(max_depth=1, max_children=1, max_variables=3))
        for limits in namespaces:
            for _ in range(8):
                center = rng.randrange(1 << 63, 1 << 64)
                self.assert_count(center-31, center+33, limits)
            # A long accepted program provides an actual hit in a sparse
            # large-PID interval, instead of testing only zero-count windows.
            raw = (((0,), (), (1,)), ((1,), (), (0,))) * 16
            center = encode(raw, limits=limits)[0]
            self.assertGreater(center.bit_length(), 64)
            result = self.assert_count(center-31, center+33, limits)
            self.assertGreaterEqual(result["covered"], 1)

    def test_finite_variable_budget_operand_edges(self):
        rng = random.Random(788034)
        for variables in (2, 3, 4, 5):
            for deltas in (None, 0):
                limits = Limits(max_depth=0, max_deltas=deltas,
                                max_variables=variables)
                for _ in range(12):
                    start = rng.randrange(1, 1 << 28)
                    self.assert_count(start, start+79, limits)

    def test_v1_is_constant_work_at_arbitrary_size(self):
        end = 1 << 10000
        for limits in (Limits(max_variables=1),
                       Limits(max_depth=0, max_variables=1),
                       Limits(max_deltas=0, max_variables=1),
                       Limits(max_depth=7, max_deltas=2,
                              max_variables=1, max_children=3)):
            result = count_unconditional(1, end, limits)
            self.assertEqual(result["total"], end-1)
            self.assertEqual(result["covered"], end-1)
            self.assertEqual(result["other"], 0)
            self.assertEqual(result["dp_states"], 0)

    def test_excessive_recursive_depth_fails_explicitly(self):
        with self.assertRaisesRegex(ValueError, "recursive counting depth"):
            count_unconditional(1, 1 << 10000,
                                Limits(max_depth=0, max_deltas=0,
                                       max_variables=2))

    def test_does_not_decode_or_materialize_interval(self):
        with patch("pid.decode", side_effect=AssertionError("census decoded a PID")):
            result = count_unconditional()
        self.assertEqual(result["total"], 2**32-1)
        self.assertGreater(result["covered"], 0)
        self.assertLess(result["dp_states"], 100000)

    def test_additivity_and_root_namespace_equivalences(self):
        namespaces = (Limits(), Limits(max_depth=0, max_deltas=0),
                      Limits(max_variables=2), Limits(max_depth=0, max_variables=4))
        for limits in namespaces:
            for start, split, stop in ((1, 65536, 2**32),
                                       (1299, 1777, 91227),
                                       (2**64-512, 2**64, 2**64+512)):
                whole = count_unconditional(start, stop, limits)
                first = count_unconditional(start, split, limits)
                second = count_unconditional(split, stop, limits)
                for key in ("total", "covered", "d0_unconditional", "other"):
                    self.assertEqual(whole[key], first[key]+second[key])
        # Accepted programs consume no deltas/children and never descend;
        # positive limits therefore leave their root alternative positions.
        base = count_unconditional()["covered"]
        for limits in (Limits(max_depth=1), Limits(max_depth=7),
                       Limits(max_children=1), Limits(max_deltas=1),
                       Limits(max_depth=2, max_deltas=4, max_children=3)):
            self.assertEqual(count_unconditional(limits=limits)["covered"], base)
        flat = count_unconditional(limits=Limits(max_depth=0))["covered"]
        self.assertEqual(count_unconditional(limits=Limits(max_children=0))["covered"], flat)

    def test_empty_intervals_and_invalid_inputs(self):
        for point in (1, 11, 2**64):
            result = count_unconditional(point, point)
            for key in ("total", "covered", "d0_unconditional", "other"):
                self.assertEqual(result[key], 0)
        for value in (True, False, 1.5, "12", None):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    count_unconditional(value, 100)
                with self.assertRaises(TypeError):
                    count_unconditional(1, value)
        for value in (-1, 0):
            with self.assertRaises(ValueError):
                count_unconditional(value, 100)
            with self.assertRaises(ValueError):
                count_unconditional(1, value)
        with self.assertRaises(ValueError):
            count_unconditional(10, 9)
        with self.assertRaises(TypeError):
            count_unconditional(limits={"max_depth": 0})


if __name__ == "__main__":
    unittest.main()
