"""Date calendars bound concrete states without bounding symbolic searches."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import unittest

from d0_small_power import NumericLimitExceeded, numeric_budget
from l0_clocks import Clock
from l0_dominant import infer
from l0_extended import algebra_parameters
from l0_generic import GenericPlan
from l0_linear import _Algebraic, _Cycle, _Dominant, _OutputBudget, _Polynomial
from test_l0_next import FIBONACCI, fibonacci_example
from test_l0_total_regression import literal


class LinearQuotaTests(unittest.TestCase):
    def test_affine_calendar_enforces_the_boundary_budget(self):
        matrix = ((1, 1, 0), (0, 1, 0), (0, -1, 1))
        drifts = ((0, 1, 0), (0, 0, 0), (0, -1, 0))
        stops = tuple(((None, Clock(0, 1, 1, (row,), (drift,))),)
                      for row, drift in zip(matrix, drifts))
        cycle = _Cycle(1, (), 0, 1, (), stops, 1, False, 0, ())
        with numeric_budget(8):
            with self.assertRaises(_OutputBudget):
                cycle.advance_core((2, 1, 3), 2, 2)
        with numeric_budget(2):
            with self.assertRaises(NumericLimitExceeded):
                cycle.advance_core((2, 1, 3), 2)
        with numeric_budget(8, aggregate_bits=4), self.assertRaises(NumericLimitExceeded):
            cycle.advance_core((2, 1, 3), 2)
        counter = (1 << 63)+17
        state = (1 << 63, 1, counter)
        with numeric_budget(64):
            self.assertEqual(cycle.window(state, 2, counter+9), (counter+9, counter))
            self.assertEqual(cycle.advance_core(state, 5, 64, strict=False),
                             ((1 << 63)+5, 1, counter-5))
            with self.assertRaises(_OutputBudget):
                cycle.advance_core(state, counter-1, 64, strict=False)

    def test_quadratic_calendar_enforces_the_boundary_budget(self):
        matrix = ((1, 1, 0), (0, 1, 1), (0, 0, 1))
        drifts = ((0, 1, 1), (0, 0, 1), (0, 0, 0))
        seconds = ((0, 0, 1), (0, 0, 0), (0, 0, 0))
        stops = tuple(((None, _Polynomial(0, 1, (row,), (drift,), (second,))),)
                      for row, drift, second in zip(matrix, drifts, seconds))
        cycle = _Cycle(1, (), 0, 1, (), stops, 2, False, 0, ())
        state = (1 << 63, 1 << 62, 1)
        with numeric_budget(64):
            self.assertEqual(cycle.advance_core(state, 1, 64, strict=False),
                             ((3 << 62), (1 << 62)+1, 1))
            with self.assertRaises(_OutputBudget):
                cycle.advance_core(state, 2, 64, strict=False)

    def test_polynomial_cancellation_preserves_a_fitting_result(self):
        matrix = ((1, -1, 0), (0, 1, -1), (0, 0, 1))
        drifts = ((0, -1, 1), (0, 0, -1), (0, 0, 0))
        seconds = ((0, 0, 1), (0, 0, 0), (0, 0, 0))
        stops = tuple(((None, _Polynomial(0, 1, (row,), (drift,), (second,))),)
                      for row, drift, second in zip(matrix, drifts, seconds))
        cycle = _Cycle(1, (), 0, 1, (), stops, 2, False, 0, ())
        with numeric_budget(8):
            self.assertEqual(cycle.advance_core((15, 5, 1), 5, 1), (0, 0, 1))

    def test_geometric_calendar_distinguishes_local_and_request_limits(self):
        clock = Clock(0, 1, 2, ((2,),), ((2,),))
        cycle = _Cycle(1, (), 0, 1, (), (((None, clock),),), 0, False, 0, ())
        with numeric_budget(8):
            for count in (2, 6):
                with self.subTest(count=count), self.assertRaises(_OutputBudget):
                    cycle.advance_core((1,), count, 2)
        with numeric_budget(2), self.assertRaises(NumericLimitExceeded):
            cycle.advance_core((1,), 6)

    def test_quadratic_root_calendar_checks_samples_and_closed_form(self):
        matrix = ((1, 1), (1, 0))
        cycle = _Algebraic(matrix, (), (matrix,), algebra_parameters(1, 1), 0, ())
        state = (1 << 62, 1 << 62)
        with numeric_budget(64):
            self.assertEqual(cycle.advance_core(state, 2, 64, strict=False), (3 << 62, 2 << 62))
            for count in (3, 9):
                with self.subTest(count=count), self.assertRaises(_OutputBudget):
                    cycle.advance_core(state, count, 64, strict=False)

    def test_quadratic_root_calendar_checks_a_stricter_local_cap(self):
        matrix = ((1, 1), (1, 0))
        cycle = _Algebraic(matrix, (), (matrix,), algebra_parameters(1, 1), 0, ())
        with numeric_budget(16):
            self.assertEqual(cycle.advance_core((128, 128), 1, 9), (256, 128))
            with self.assertRaises(_OutputBudget):
                cycle.advance_core((128, 128), 1, 8)

    def test_algebraic_estimate_leaves_an_exact_route_at_the_quota(self):
        matrix = ((1, 1), (1, 0))
        cycle = _Algebraic(matrix, (), (matrix,), algebra_parameters(1, 1), 0, ())
        self.assertEqual(cycle.advance_core((1, 1), 12), (377, 233))
        with numeric_budget(9):
            for cap in (None, 12):
                with self.subTest(cap=cap), self.assertRaises(_OutputBudget):
                    cycle.advance_core((1, 1), 12, cap)

        values, expected = fibonacci_example(27)
        plan = GenericPlan(FIBONACCI, 5)
        self.assertEqual(plan.prepare_next(3), 3)
        with numeric_budget(19):
            self.assertIsNone(plan._next.try_full(values, 65))
            self.assertEqual(plan.run(values, 65).values, expected)
            stop = plan.run(values, 65, 2)
        replay = literal(FIBONACCI, values, 65, 2)
        self.assertEqual(replay.first_zero, 27)
        self.assertEqual((stop.values, stop.steps, stop.first_zero), (replay.values, replay.steps, replay.first_zero))

    def test_required_linear_plan_can_cross_a_wider_unpublished_boundary(self):
        # The countdown creates one unit per pass. Its last tick clears the bank.
        rows = (((0, 1), (), (2,)), ((2,), (0,), (1, 3)), ((3,), (2,), ()), ((2,), (), (1,)))
        values = (7, 1, 0, 4)
        plan = GenericPlan(rows, 4)
        self.assertTrue(plan.prepare_linear(depth=1))
        self.assertEqual(literal(rows, values, 6).values[-1], 10)
        with numeric_budget(3):
            actual = plan.run(values, 65)
            self.assertEqual(actual.values, (0, 1, 0, 0))
            self.assertGreater(actual.stats['jumped_passes'], 0)

    def test_dominant_samples_and_periodic_outputs_obey_the_local_cap(self):
        matrix = ((0, 1, 0, 0), (0, 0, 1, 0), (1, 1, 1, 0), (0, 0, 0, 1))
        cycle = _Dominant(matrix, (), (matrix,), infer(matrix), 0, (), True)
        with numeric_budget(8):
            for count, state in ((1, (1, 1, 1, 4)), (12, (0, 0, 0, 4))):
                for strict in (True, False):
                    with self.subTest(count=count, strict=strict), self.assertRaises(_OutputBudget):
                        cycle.advance_core(state, count, 2, strict=strict)
                self.assertEqual(cycle.advance_core(state, count, 3)[-1], 4)
        state = (1, 1, 1, 4)
        self.assertEqual(cycle.advance_core(state, 9), (105, 193, 355, 4))
        with numeric_budget(9), self.assertRaises(_OutputBudget):
            cycle.advance_core(state, 9)
