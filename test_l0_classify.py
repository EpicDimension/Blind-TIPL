"""All-input partition, conservative transitions and original-PC clocks."""
from itertools import product
import random
import unittest

from l0_classify import (ControlLimits, Cone, classify_control, graph_class,
                         normal, project_control)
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
