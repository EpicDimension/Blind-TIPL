"""Quota declines and exact exits in the L0 flat calendar."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import unittest
from unittest.mock import patch

from d0_small_power import NumericLimitExceeded, numeric_budget
from l0_clocks import Clock
from l0_flat import FlatPlan
from l0_generic import GenericPlan, _replay_live


class FlatQuotaTests(unittest.TestCase):
    def test_oversized_live_output_from_multiple_recipes(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)), ((3,), (1,), (4, 5)),
                ((4,), (), (3,)), ((5,), (), (3,)))
        values, stop = (2, 100, 0, 1, 0, 0), 0
        cold = GenericPlan(rows, 6)
        prepared = GenericPlan(rows, 6)
        self.assertTrue(prepared.prepare_flat(force=True))
        with numeric_budget(32):
            self.assertIsNone(FlatPlan(rows, 6).run(values, 5000, stop))
            for plan in (cold, prepared):
                with self.subTest(plan=plan):
                    with self.assertRaises(NumericLimitExceeded):
                        plan.run(values, 5000, stop)
                    answer = plan.run_bounded(values, 5000, stop)
                    self.assertEqual((answer.status, answer.steps), ('NEVER', 5000))

            # Enter the calendar directly, with sufficient horizon to cook
            # FlatPlan during the first abstract dispatch.
            with patch.object(GenericPlan, 'dynamic', False):
                discovered = GenericPlan(rows, 6)
                with self.assertRaises(NumericLimitExceeded):
                    discovered.run(values, 50000, stop)
                self.assertIsInstance(discovered._flat, FlatPlan)

    def test_dead_exponential_output_fits_after_the_final_pass(self):
        rows = (((0, 1), (), (2,)), ((3,), (), (4, 5)), ((4,), (), (3,)),
                ((5,), (), (3,)), ((3,), (1,), ()), ((2,), (), (1,)))
        counter = (1 << 96) + 13
        values, expected = (counter, 1, 0, 1 << 127, 0, 0), (0, 1, 0, 0, 0, 0)
        for prepared in (False, True):
            with self.subTest(prepared=prepared), numeric_budget(128):
                plan = GenericPlan(rows, 6)
                if prepared:
                    self.assertTrue(plan.prepare_flat(force=True))
                outcome = plan.run(values, counter+3, 3)
                self.assertEqual((outcome.values, outcome.steps, outcome.first_zero, outcome.status),
                                 (expected, counter+1, counter+1, 'FOUND'))
                self.assertLess(outcome.stats['literal_passes'], 256)
                date = plan.run_bounded(values, counter+3, 3)
                self.assertEqual((date.status, date.steps), ('FOUND', counter+1))
                outcome = plan.run(values, counter+3)
                self.assertEqual((outcome.values, outcome.steps, outcome.first_zero, outcome.status),
                                 (expected, counter+3, None, 'UP_TO'))

    def test_last_signed_matrix_and_clock_receive_the_active_quota(self):
        matrix = ((2, -1, 0), (0, 1, 0), (0, 0, 1))
        clock = Clock(0, 1, 2, ((1, 0, 0),), ((1, -1, 0),))
        with (numeric_budget(32),
              patch('l0_generic.power_apply', side_effect=AssertionError('unbounded matrix power')),
              patch('l0_clocks.scalar_sum', side_effect=AssertionError('unbounded clock power'))):
            for outputs in ((), (clock,)):
                with self.subTest(clock=bool(outputs)):
                    self.assertIsNone(_replay_live((2, 1), (None, 1),
                                                   ((matrix, 1 << 96, outputs),), 1))
