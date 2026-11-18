"""Sentinel and original-PC contracts of the bounded scalar fallback."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from itertools import product
import unittest

from l0_calendar import BIG, abstract_pass
from test_l0_total_regression import literal, random_cases


class AbstractKernelTests(unittest.TestCase):
    def test_integer_validation_preserves_conversion_and_errors(self):
        import numpy as np
        from l0_generic import GenericPlan, _natural

        class Indexed:
            def __index__(self):
                return 7

        class Integer(int):
            pass

        for value, expected in ((0, 0), (1 << 8192, 1 << 8192), (np.int64(13), 13),
                                (Integer(9), 9), (Indexed(), 7)):
            got = _natural(value, 'test')
            self.assertEqual(got, expected)
            self.assertIs(type(got), int)
        for value in (-1, Integer(-1), True, False, np.bool_(True), np.bool_(False),
                      np.int64(-1), 1.5, '1', None):
            with self.assertRaisesRegex(ValueError, 'test must be a natural integer'):
                _natural(value, 'test')
        plan = GenericPlan((((0,), (), (1,)),), 2)
        result = plan.run((np.int64(7), Indexed()), np.int64(1), np.int64(0))
        self.assertEqual((result.values, result.steps, result.status), ((0, 14), 1, 'FOUND'))

    def test_fixed_orbit_does_not_reduce_a_huge_count(self):
        from l0_orbits import EpochGraph

        class NoModulo(int):
            def __add__(self, other):
                raise AssertionError('a fixed orbit needs no count arithmetic')

            __radd__ = __add__
            __sub__ = __add__

            def __mod__(self, other):
                raise AssertionError('a fixed orbit needs no modulo')

        graph = EpochGraph(lambda mask: (mask, None))
        graph.run(17, 2)
        route = graph.nodes[17].route
        self.assertEqual(route.after(NoModulo(1 << 8192)), 17)
        before = graph.export(), graph.bytes
        self.assertEqual(graph.run(17, (1 << 8192)+29), (17, None, 0))
        self.assertEqual((graph.export(), graph.bytes), before)
        tail = EpochGraph(lambda mask: (17 if mask == 2 else mask, None))
        tail.run(2, 3)
        self.assertEqual(tail.nodes[2].route.after(NoModulo(1 << 8192)), 17)
        self.assertEqual(tail.run(2, (1 << 8192)+29), (17, None, 0))

    def test_finite_values_original_pc_and_all_guard_counts(self):
        # All roles remain disjoint within an original instruction. The two
        # delta banks also cover exact ties, which clear both coordinates.
        for sources in ((0,), (0, 1)):
            for guards in ((), (2,), (2, 3)):
                for targets in ((), (4,), (4, 5)):
                    rows = ((sources, guards, targets),)
                    for values in product(range(3), repeat=6):
                        expected = literal(rows, values, 1).values
                        self.assertEqual(abstract_pass(rows, values, 100), expected,
                                         (rows, values))

    def test_big_source_guard_and_zero_minimum(self):
        cases = (
            ((((0,), (), (2,)),), (BIG, 3, 0), (0, 3, BIG)),
            ((((0,), (1,), (2,)),), (BIG, BIG, 0), (0, BIG, BIG)),
            ((((0,), (1, 2), (3,)),), (BIG, BIG, 0, 7), (BIG, BIG, 0, 7)),
            ((((0, 1), (), (2,)),), (BIG, 0, 7), (BIG, 0, 7)),
            ((((0, 1), (), (2,)),), (0, BIG, 7), (0, BIG, 7)),
            ((((0, 1), (), (2,)),), (BIG, 3, 0), (BIG, 0, 3)),
            ((((0, 1), (), (2,)),), (3, BIG, 0), (0, BIG, 3)),
            ((((0, 1), (), (2,)),), (3, 3, 0), (0, 0, 3)),
        )
        for rows, values, expected in cases:
            self.assertEqual(abstract_pass(rows, values, 100), expected)
            concrete = tuple(10**9 if x is BIG else x for x in values)
            actual = literal(rows, concrete, 1).values
            for value, witness in zip(expected, actual):
                self.assertTrue(witness > 100 if value is BIG else witness == value)
        with self.assertRaises(AssertionError):
            abstract_pass((((0, 1), (), (2,)),), (BIG, BIG, 0), 100)

    def test_nonconsumed_flags_preserve_zero_and_big(self):
        rows = (((0,), (), (1,)), ((2,), (1,), (3,)))
        self.assertEqual(abstract_pass(rows, (0, 0, 7, BIG), 100, {0, 2}),
                         (0, 0, 7, BIG))
        self.assertEqual(abstract_pass(rows, (1, 0, 7, 0), 100, {0, 2}),
                         (0, BIG, 0, BIG))
        self.assertEqual(abstract_pass(rows, (1, BIG, 7, BIG), 100, {0, 2}),
                         (0, BIG, 0, BIG))

    def test_multiple_instruction_programs_against_literal(self):
        for case in random_cases(202610220112, 300):
            current = case.values
            for _ in range(7):
                expected = literal(case.rows, current, 1).values
                self.assertEqual(abstract_pass(case.rows, current, 10**100), expected)
                current = expected


if __name__ == '__main__':
    unittest.main()
