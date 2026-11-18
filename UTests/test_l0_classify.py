"""All-input partition, conservative transitions and original-PC clocks."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from itertools import product
import random
import unittest

from l0_classify import (ControlLimits, Cone, classify_control, graph_class,
                         _Deferred, _Work, _feasible, normal, project_control)
from l0_clocks import dot, identity, matvec
from test_l0_total_regression import literal, random_cases


class ControlClassificationTests(unittest.TestCase):
    def test_primitive_normalization_preserves_signs_and_arbitrary_integers(self):
        primitive = (0, 1, -(1 << 2048))
        self.assertIs(normal(primitive), primitive)
        self.assertEqual(normal(list(primitive)), primitive)
        self.assertEqual(normal((0, 0, 0)), ())
        self.assertEqual(normal(()), ())
        self.assertEqual(normal((0, -6, 12)), (0, -1, 2))
        self.assertEqual(normal((0, -6, 12), True), (0, 1, -2))
        self.assertEqual(normal((0, -1, 2), True), (0, 1, -2))
        self.assertEqual(normal((0, 1, -2), True), (0, 1, -2))
        for scalar in (1, 3, 1 << 4096):
            self.assertEqual(normal(tuple(scalar*v for v in primitive)), primitive)

    def test_primitive_carry_keeps_exact_work_and_coefficient_boundaries(self):
        # The zero-pivot inequality starts nonprimitive. The other row's raw
        # elimination reaches coefficient 2 before normalization removes it.
        raw = Cone((((0, 0, 6), True), ((1, -1, 0), False)), ((4, 4, 0),))
        canonical = Cone((((0, 0, 1), True), ((1, -1, 0), False)), ((1, 1, 0),))
        profiles = (
            (ControlLimits(), True, {'work': 16, 'equality_pivots': 1, 'projection_pivots': 2, 'pairs': 0}),
            (ControlLimits(coefficient_bits=2), True,
             {'work': 16, 'equality_pivots': 1, 'projection_pivots': 2, 'pairs': 0}),
            (ControlLimits(coefficient_bits=1), None, {'work': 7}),
            (ControlLimits(rows=1), None, {'work': 13, 'equality_pivots': 1}),
        )
        for limits, expected, counts in profiles:
            for cone, primitive in ((raw, False), (canonical, True)):
                with self.subTest(limits=limits, primitive=primitive):
                    work = _Work(limits)
                    self.assertIs(_feasible(cone, work, primitive=primitive), expected)
                    self.assertEqual(dict(work.counts), counts)
        for cone, primitive in ((raw, False), (canonical, True)):
            work = _Work(ControlLimits(work=15))
            with self.subTest(primitive=primitive), self.assertRaisesRegex(_Deferred, 'CONTROL_WORK_BUDGET'):
                _feasible(cone, work, primitive=primitive)
            self.assertEqual(dict(work.counts),
                             {'work': 16, 'equality_pivots': 1, 'projection_pivots': 1})

    def assert_partition(self, rows, width, values):
        report = classify_control(rows, width)
        self.assertTrue(report.closed, report.describe())
        projected, names = project_control(rows)
        for original in values:
            x = tuple(original[v] for v in names)
            hits = [i for i, region in enumerate(report.regions) if region.cone.matches(x)]
            self.assertEqual(len(hits), 1, (rows, x, hits))
            index = hits[0]
            y = literal(projected, x, 1).values
            self.assertEqual(matvec(report.regions[index].matrix, x), y)
            following = [i for i, region in enumerate(report.regions) if region.cone.matches(y)]
            self.assertEqual(len(following), 1)
            self.assertTrue(report.adjacency[index] >> following[0] & 1)
        return report

    def test_equality_tie_has_one_region(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        report = self.assert_partition(rows, 3, product(range(5), repeat=3))
        self.assertTrue(report.flat)
        self.assertTrue(report.all_clocks)

    def test_original_pc_guards_and_late_refills(self):
        rows = (((0,), (2,), (1,)), ((1, 3), (), (2,)),
                ((2,), (), (4,)), ((4,), (0,), (3,)))
        self.assert_partition(rows, 5, product(range(3), repeat=5))

    def test_symbolically_zero_amount_does_not_split_guard(self):
        rows = (((0,), (), (1,)), ((0, 1), (2,), (3,)))
        report = self.assert_partition(rows, 4, product(range(3), repeat=4))
        self.assertEqual(len(report.regions), 1)

    def test_unknown_cones_keep_sound_edges(self):
        rows = (((0, 1), (2,), (3,)), ((3,), (), (0, 2)))
        report = classify_control(rows, 4, ControlLimits(pairs=0, rows=0))
        self.assertTrue(report.closed)
        self.assertGreater(report.work.get('unknown_conservative', 0), 0)
        projected, names = project_control(rows)
        for x in product(range(4), repeat=len(names)):
            found = [i for i, region in enumerate(report.regions) if region.cone.matches(x)]
            self.assertEqual(len(found), 1)
            y = literal(projected, x, 1).values
            following = [i for i, region in enumerate(report.regions) if region.cone.matches(y)]
            self.assertEqual(len(following), 1)
            self.assertTrue(report.adjacency[found[0]] >> following[0] & 1)

    def test_graph_budget_is_not_a_partial_closed_certificate(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0, 1)))
        for limits in (ControlLimits(leaves=0), ControlLimits(queries=0),
                       ControlLimits(work=0), ControlLimits(cells=0)):
            report = classify_control(rows, 3, limits)
            self.assertEqual(report.label, 'DEFERRED')
            self.assertFalse(report.closed)
            self.assertFalse(report.all_clocks)
            self.assertEqual(report.regions, ())

    def test_cycle_clocks_replay_the_header_matrix(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        report = classify_control(rows, 3)
        self.assertTrue(report.all_clocks)
        for recipe in report.recipes:
            forms = tuple(dict.fromkeys(tuple(row for row, _ in recipe.predicates)+recipe.readers))
            self.assertEqual(len(forms), len(recipe.clocks))
            for x in product(range(3), repeat=len(report.names)):
                y = x
                for k in range(recipe.warm+40):
                    if k >= recipe.warm:
                        for form, clock in zip(forms, recipe.clocks):
                            self.assertEqual(clock.value(x, k), dot(form, y))
                    y = matvec(recipe.matrix, y)

    def test_random_closed_graphs_cover_all_tested_values(self):
        rng = random.Random(202610212220)
        for case in random_cases(202610212220, 100):
            report = classify_control(case.rows, len(case.values))
            if not report.closed:
                continue
            projected, names = project_control(case.rows)
            for trial in range(16):
                x = tuple(rng.randrange(8) for _ in names)
                found = [i for i, region in enumerate(report.regions) if region.cone.matches(x)]
                self.assertEqual(len(found), 1, (case, x, report.describe()))
                y = literal(projected, x, 1).values
                following = [i for i, region in enumerate(report.regions) if region.cone.matches(y)]
                self.assertEqual(len(following), 1)
                self.assertTrue(report.adjacency[found[0]] >> following[0] & 1)

    def test_graph_partition_distinguishes_a_simple_and_branching_scc(self):
        self.assertEqual(graph_class((2, 1))[0], 'CLOSED_FLAT')
        self.assertEqual(graph_class((3, 1))[0], 'CLOSED_NONFLAT')


if __name__ == '__main__':
    unittest.main()
