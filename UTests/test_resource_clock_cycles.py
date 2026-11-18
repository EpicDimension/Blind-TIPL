"""A bounded prefix must not hide a later proof of an inactive delta."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from d0 import Pool
from test_d0_sqlite import Native
from test_nonrenewable import rotation
from test_resources import L0, literal, prepared


def incompatible_clocks():
    first, second = tuple(range(3, 7)), tuple(range(8, 14))
    rows = (((0, 1), (first[0], second[0]), (2,)), ((2,), (), (0,)))
    rows += rotation(first, 7)+rotation(second, 14)
    initial = dict.fromkeys(range(15), 0)
    initial.update({0: 3, 1: (1 << 5000)+7, first[0]: 1, second[1]: 1})
    return rows, initial


class ResourceClockCycles(unittest.TestCase):
    def test_complete_cycle_crossing_does_not_replay_the_proved_endpoint(self):
        rows = (((0,), (), (1,)), ((1, 2), (), (0,)))
        fuel = (1 << 512)+5
        plan, _, values, labels = prepared(rows, {0: 3, 1: 0, 2: fuel})
        solver = plan.parts[0].solver()
        active = 1 << labels[2]
        route = solver._route(active | 1 << labels[0])
        shadow = solver._shadow.__func__
        observed = []

        def measure(self, active, route, values, steps, cap=None, capped=None):
            observed.append(steps)
            return shadow(self, active, route, values, steps, cap, capped)

        expected = (fuel+2)//3
        with patch.object(type(solver), '_shadow', measure):
            self.assertEqual(solver._event(active, route, values, expected, fuel+1, {}), expected)
        self.assertEqual(observed, [0])

    def test_a_new_cycle_phase_cooks_only_the_requested_short_prefix(self):
        positions = tuple(range(3, 34))
        rows = (((0, 1), (positions[0],), (2,)), ((2,), (), (0,)))+rotation(positions, 34)
        initial = dict.fromkeys(range(35), 0)
        initial.update({0: 3, 1: (1 << 5000)+7, positions[0]: 1})
        plan, program, values, labels = prepared(rows, initial)
        self.assertEqual(plan.apply(values, 100), literal(program, values, 100))
        # This phase is thirty steps away from the shared cycle origin, but
        # the query only needs three of those steps.
        changed = list(values)
        changed[labels[positions[0]]], changed[labels[positions[1]]] = 0, 1
        before = plan.pool.stats()['resource_operators']
        self.assertEqual(plan.apply(changed, 3), literal(program, changed, 3))
        self.assertLessEqual(plan.pool.stats()['resource_operators']-before, 6)
        solver = plan.parts[0].solver()
        original_mask = sum(1 << i for i, value in enumerate(values) if value)
        changed_mask = sum(1 << i for i, value in enumerate(changed) if value)
        self.assertIs(solver._route(original_mask)[1], solver._route(changed_mask)[1])

    def test_short_queries_then_an_unbounded_incompatible_guard_query(self):
        raw, initial = incompatible_clocks()
        plan, program, values, labels = prepared(raw, initial)
        # The first guard is positive at 0 mod 4; the second at 5 mod 6.
        # Their parities disagree. No positive delta can ever occur.
        horizon = 1 << 6000
        expected = literal(program, values, horizon % 12)
        self.assertEqual(plan.apply(values, 7), literal(program, values, 7))
        self.assertIsNone(plan.first_zero(values, labels[0]))
        self.assertIsNone(plan.first_zero(values, labels[1]))
        self.assertEqual(plan.apply(values, horizon), expected)
        with Native() as native:
            identifier = native.request(f'analyze {plan.pid} 0 - - -')['id']
            text = str(len(values))+' '+' '.join(map(str, values))
            observed = native.request(f'applyl0 {identifier} 7 {text}')
            self.assertEqual(tuple(observed['values']), literal(program, values, 7))
            for variable in (0, 1):
                self.assertIsNone(native.request(f'firstzeroknown {identifier} {labels[variable]} {text}')['step'])
            self.assertEqual(tuple(native.request(f'applyl0 {identifier} {horizon} {text}')['values']), expected)

    def test_sqlite_partial_prefix_can_later_be_completed_into_a_cycle(self):
        raw, initial = incompatible_clocks()
        plan, program, values, labels = prepared(raw, initial)
        expected = literal(program, values, 4)
        plan.apply(values, 7)
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as folder:
            path = Path(folder)/'partial.sqlite3'
            plan.pool.save(path)
            restored = Pool(path).analyze(plan.pid, L0)
            self.assertIsNone(restored.first_zero(values, labels[0]))
            self.assertEqual(restored.apply(values, 1 << 6000), expected)
            with Native() as native:
                native.request('load '+str(path))
                identifier = native.request(f'analyze {plan.pid} 0 - - -')['id']
                text = str(len(values))+' '+' '.join(map(str, values))
                self.assertIsNone(native.request(f'firstzeroknown {identifier} {labels[0]} {text}')['step'])
                self.assertEqual(tuple(native.request(f'applyl0 {identifier} {1 << 6000} {text}')['values']), expected)
                native.request('save '+str(path))
            self.assertEqual(Pool(path).analyze(plan.pid, L0).apply(values, 1 << 6000), expected)


if __name__ == '__main__':
    unittest.main()
