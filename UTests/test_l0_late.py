"""Exact boundaries around a late exit with an unmaterialized power."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import unittest
from unittest.mock import patch

from d0 import Pool
from d0_small_power import numeric_budget
from l0_generic import GenericPlan
from l0_late import _Power, suffix
from l0_words import Ledger
from test_l0_calendar_progress import native_session, request
from test_l0_four import L0, program
from test_l0_total_regression import literal


PID = 18446744073679859047
UNIVERSAL_PID = 18446744073684581369


class LateCalendarTests(unittest.TestCase):
    def test_symbolic_suffix_checks_all_phases_and_guard_cancellation(self):
        # The equal geometric quantities cancel on a delta. One phase sees
        # the stored value and the second transfers it back before the cut.
        rows = (((0, 1), (), ()), ((2,), (), (3,)), ((3,), (0,), (2,)))
        initial = ((0, 1), (0, 1), (7, 0), (0, 0))
        scale = _Power(2, 1 << 96)
        self.assertEqual(suffix(rows, scale, initial, 5, 2)[:2], ('FOUND', 1))
        self.assertEqual(suffix(rows, scale, initial, None, 2)[:2], ('FOUND', 1))
        self.assertIsNone(scale.value)

    def test_real_late_exit_without_materializing_the_state(self):
        part = Pool().analyze(PID, L0).parts[0]
        rows, width = part.word.program, part.word.width
        plan = GenericPlan(rows, width, ledger=Ledger())
        saved = plan.export()
        self.assertEqual(plan.prepare_late(), 1)
        self.assertEqual(plan.export(), saved)
        power = 1 << 97
        values = (1, 2, 32*power, 2, 32*power, power, 73)
        at = power//2
        with (numeric_budget(128),
              patch.object(_Power, 'sign', autospec=True, side_effect=_Power.sign) as sign):
            for horizon, expected in ((at-1, ('UP_TO', at-1)), (at, ('FOUND', at)), (at+1, ('FOUND', at))):
                got = plan.run_bounded(values, horizon, 5)
                self.assertEqual((got.status, got.steps), expected)
            self.assertEqual(plan.first_zero_global(values, 5).steps, at)
            self.assertEqual(plan.first_zero_global(values, 0).status, 'NEVER')
        self.assertTrue(sign.called)
        self.assertTrue(all(call.args[0].value is None for call in sign.call_args_list))
        self.assertEqual(GenericPlan(rows, width, ledger=Ledger(0, 0)).prepare_late(), 0)

    def test_dates_can_reuse_the_width_already_reached_in_the_prefix(self):
        part = Pool().analyze(PID, L0).parts[0]
        rows, width = part.word.program, part.word.width
        plan = GenericPlan(rows, width, ledger=Ledger())
        self.assertEqual(plan.prepare_late(), 1)
        values, horizon, stop = (1, 10, 10, 5, 5, 12, 1), 150, 5
        expected = literal(rows, values, horizon, stop)
        with numeric_budget(4):
            result = plan._late.dates(values, horizon, stop)
            self.assertIsNotNone(result)
            self.assertEqual((result.status, result.steps), ('FOUND', expected.first_zero))
            self.assertGreater(result.stats['jumped_passes'], 0)

    def test_universal_calendar_matches_original_passes(self):
        rows, width = program(UNIVERSAL_PID)
        plan = GenericPlan(rows, width, ledger=Ledger())
        self.assertEqual(plan.prepare_late(), 3)
        power = 1 << 10
        cases = ((power-1, power-1, power, 11, power+1, 0, 32*power, 32*power, power),
                 (1,)*width, tuple(range(width)))
        for values in cases:
            for stop in range(width):
                expected = literal(rows, values, 3001, stop)
                exact = plan.run_bounded(values, 3001, stop)
                self.assertEqual(exact.steps if exact.status == 'FOUND' else None, expected.first_zero)
                unbounded = plan.first_zero_global(values, stop)
                self.assertIn(unbounded.status, ('FOUND', 'NEVER'))
                if expected.first_zero is not None:
                    self.assertEqual((unbounded.status, unbounded.steps), ('FOUND', expected.first_zero))

    def test_full_stop_uses_the_same_exact_boundary(self):
        part = Pool().analyze(PID, L0).parts[0]
        rows, width = part.word.program, part.word.width
        plan = GenericPlan(rows, width, ledger=Ledger())
        self.assertEqual(plan.prepare_late(), 1)
        fuel = 1 << 10
        values = (1, 2, 32*fuel, 2, 32*fuel, fuel, 73)
        for horizon in (fuel//2-1, fuel//2, fuel//2+2):
            actual = plan.run(values, horizon, 5)
            expected = literal(rows, values, horizon, 5)
            self.assertEqual((actual.values, actual.steps, actual.first_zero),
                             (expected.values, expected.steps, expected.first_zero))

    def test_native_late_global_and_bounded_stop(self):
        part = Pool().analyze(PID, L0).parts[0]
        rows, width = part.word.program, part.word.width
        fuel = 1 << 97
        values = (1, 2, 32*fuel, 2, 32*fuel, fuel, 73)
        at = fuel//2
        recipe, before, at_stop, after, global_stop, never = native_session(rows, width, (
            'Y', request(at-1, 5, 1, values), request(at, 5, 1, values), request(at+1, 5, 1, values),
            request(0, 5, 2, values), request(at+1, 0, 1, values)))
        self.assertEqual(recipe['kind'], 1)
        self.assertEqual((before, at_stop, after, global_stop), ((1, at-1), (0, at), (0, at), (0, at)))
        self.assertEqual(never[0], 2)

    def test_native_universal_late_recipe_covers_all_readers(self):
        rows, width = program(UNIVERSAL_PID)
        fuel = 1 << 10
        values = (fuel-1, fuel-1, fuel, 11, fuel+1, 0, 32*fuel, 32*fuel, fuel)
        horizon = 3001
        expected = [literal(rows, values, horizon, v).first_zero for v in range(width)]
        commands = [f'Z {horizon} {v} 1 ' + ' '.join(map(str, values)) for v in range(width)]
        commands += [f'Z 0 {v} 2 ' + ' '.join(map(str, values)) for v in range(width)]
        recipe, *results = native_session(rows, width, ['Y', *commands])
        self.assertEqual(recipe['kind'], 3)
        for exact, bounded, global_date in zip(expected, results[:width], results[width:], strict=True):
            self.assertEqual(bounded[1] if bounded[0] == 0 else None, exact)
            self.assertIn(global_date[0], (0, 2))
            if exact is not None:
                self.assertEqual(global_date[:2], (0, exact))
