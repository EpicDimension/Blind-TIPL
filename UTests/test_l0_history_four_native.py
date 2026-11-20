"""GMP execution and STOP checks for the SCC-scoped fourth policy."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from random import Random
import unittest
from unittest.mock import patch

from d0 import Pool
from l0_generic import GenericPlan
from l0_words import Ledger
from test_l0_calendar_progress import native_session, request
from test_l0_four import L0
from test_l0_total_regression import literal


CASES = (
    (18446744073693309541, 1),
    (18446744073693425755, 2),
    (18446744073689298355, 3),
    (18446744073693488540, 3),
    (18446744073700091013, 3),
)


def pending_rows(pid):
    part, = (part for part in Pool().analyze(pid, L0).parts if not part.word.supported)
    return part.word.program, part.word.width


class HistoryFourNative(unittest.TestCase):
    def test_cold_python_history_reuses_the_original_control_report(self):
        rows, width = pending_rows(18446744073694441019)
        values = tuple(1+(7*i+987459) % 5 for i in range(width))
        plan = GenericPlan(rows, width, ledger=Ledger())
        with patch('l0_history_four.classify_control', side_effect=AssertionError('duplicate control report')):
            date = plan._new_global_static(values, plan.consumed[0])
        self.assertEqual((date.status, date.steps, date.certificate), ('NEVER', 5, 'history4'))
        self.assertEqual(plan._four.kind, 1)

    def test_ready_history_keeps_the_never_proof(self):
        rows, width = pending_rows(18446744073677215317)
        values = (1, 3, 5, 3, 5, 0, 0)
        plan = GenericPlan(rows, width, ledger=Ledger())
        self.assertEqual(plan.prepare_history_four(), 3)
        date = plan.run_bounded(values, 64, 0)
        self.assertEqual((date.status, date.steps, date.certificate), ('NEVER', 64, 'history4'))
        recipe, native = native_session(rows, width, ['H', request(64, 0, 1, values)])
        self.assertEqual(recipe['kind'], 3)
        self.assertEqual(native, (2, 64))

    def test_four_policy_state_and_stop_with_gmp_integers(self):
        rows, width = pending_rows(CASES[0][0])
        self.assertEqual(width, 7)
        a = (1 << 192)+17
        horizon = (1 << 96)+3
        initial = (a, 0, 0, 0, 0, 0, 0)
        stopped = (a, 0, a, 0, 0, 0, 0)
        turns = horizon//4
        expected = (a, 0, 0, (2*turns+2)*a, a, (2*turns+1)*a, 0)
        result_at_stop = (a, 0, 0, 2*a, a, a, 0)
        recipe, state, stop, date, global_date, stats = native_session(rows, width, [
            'H', request(horizon, None, 0, initial), request(horizon, 2, 0, stopped),
            request(horizon, 2, 1, stopped), request(0, 2, 2, stopped), 'S',
        ])
        self.assertEqual(recipe['kind'], 1)
        self.assertEqual(state, (1, horizon, *expected))
        self.assertEqual(stop, (0, 2, *result_at_stop))
        self.assertEqual((date, global_date), ((0, 2), (0, 2)))
        self.assertGreater(int(stats['jumped_passes']), 1 << 95)

    def test_four_policy_python_state_and_budgets(self):
        rows, width = pending_rows(CASES[0][0])
        plan = GenericPlan(rows, width, ledger=Ledger())
        snapshot = plan.export()
        self.assertEqual(plan.prepare_history_four(), 1)
        self.assertEqual(plan.export(), snapshot)
        self.assertEqual(GenericPlan(rows, width, ledger=Ledger(0, 0)).prepare_history_four(), 0)
        self.assertEqual(plan._four.depth, 4)
        a = (1 << 192)+17
        horizon = (1 << 96)+3
        turns = horizon//4
        output = (a, 0, 0, (2*turns+2)*a, a, (2*turns+1)*a, 0)
        result = plan.run((a, 0, 0, 0, 0, 0, 0), horizon)
        self.assertEqual((result.values, result.steps), (output, horizon))
        self.assertGreater(result.stats['jumped_passes'], 1 << 95)
        stopped = (a, 0, a, 0, 0, 0, 0)
        stop = plan.run(stopped, horizon, 2)
        self.assertEqual((stop.values, stop.steps, stop.first_zero), ((a, 0, 0, 2*a, a, a, 0), 2, 2))
        self.assertEqual(plan.run_bounded(stopped, horizon, 2).steps, 2)
        self.assertEqual(plan.first_zero_global(stopped, 2).steps, 2)

    def test_history_keys_after_one_or_many_turns_match_literal_passes(self):
        rows, width = pending_rows(18446744073693425755)
        # Both inputs leave a three-phase cycle before STOP. They complete
        # one and nine turns respectively, then encounter different policies.
        for initial, stop_at, skipped in (((25, 11, 0, 11, 5, 61), 12, 3),
                                          ((5, 2, 1, 61, 0, 61), 44, 27)):
            with self.subTest(initial=initial):
                plan = GenericPlan(rows, width, ledger=Ledger())
                self.assertEqual(plan.prepare_history_four(), 2)
                four = plan._four
                expected = literal(rows, initial, 50, 0)
                self.assertEqual(expected.first_zero, stop_at)
                with patch.object(four, 'cycles', wraps=four.cycles) as anchors:
                    date = plan.first_zero_global(initial, 0)
                self.assertEqual((date.status, date.steps, date.certificate), ('FOUND', stop_at, 'history4'))
                self.assertGreaterEqual(date.stats['jumped_passes'], skipped)

                # An accelerated lookup may skip literal windows. Every key
                # it actually consults must occur in the same order.
                state, key, windows = initial, 0, []
                for step in range(stop_at):
                    policy = four._find(tuple(state[i] for i in four.names))
                    key = (key * four.policy_count + policy) % four.policy_count**4
                    if step >= 3:
                        windows.append(key)
                    state = literal(rows, state, 1).values
                ordered = iter(windows)
                self.assertTrue(anchors.get.called)
                for lookup in anchors.get.call_args_list:
                    self.assertIn(lookup.args[0], ordered)

                full_state = literal(rows, initial, 50).values
                stopped = plan.run(initial, 50, 0)
                self.assertEqual((stopped.values, stopped.steps, stopped.first_zero),
                                 (expected.values, stop_at, stop_at))
                self.assertEqual(plan.run(initial, 50).values, full_state)
                recipe, native_date, native_stop, native_state = native_session(rows, width, [
                    'H', request(0, 0, 2, initial), request(50, 0, 0, initial),
                    request(50, None, 0, initial),
                ])
                self.assertEqual(recipe['kind'], 2)
                self.assertEqual(native_date, (0, stop_at))
                self.assertEqual(native_stop, (0, stop_at, *expected.values))
                self.assertEqual(native_state, (1, 50, *full_state))

    def test_all_existing_reader_kinds_against_original_rows(self):
        rng = Random(54493)
        for pid, kind in CASES:
            with self.subTest(pid=pid):
                rows, width = pending_rows(pid)
                commands, expected = ['H'], []
                for values in ((1,)*width, tuple(rng.randrange(9) for _ in range(width))):
                    for horizon in (1, 65, 257):
                        for stop in (None, *range(width)):
                            want = literal(rows, values, horizon, stop)
                            commands.append(request(horizon, stop, 0, values))
                            expected.append((0, want))
                            if stop is not None:
                                commands.append(request(horizon, stop, 1, values))
                                expected.append((1, want))
                recipe, *answers = native_session(rows, width, commands)
                self.assertEqual(recipe['kind'], kind)
                for got, (mode, want) in zip(answers, expected, strict=True):
                    if mode == 0:
                        code, elapsed, *state = got
                        self.assertEqual((tuple(state), elapsed, code == 0),
                                         (want.values, want.steps, want.first_zero is not None))
                    else:
                        code, date = got
                        self.assertEqual(code == 0, want.first_zero is not None)
                        if code == 0:
                            self.assertEqual(date, want.first_zero)
