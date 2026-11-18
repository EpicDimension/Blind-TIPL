"""Exact state cycles ahead of the abstract rate/ladder evaluator."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from d0 import Pool
from l0_generic import GenericPlan
from pid import Limits, decode
from test_d0_sqlite import Native
from test_l0_generic_wire import native
from test_l0_total_regression import literal


L0 = Limits(max_depth=0)
HORIZON = (1 << 96)+13
CASES = (
    (18446744073706511741, (8, 16394, 11, 9, 2, 5, 9, 2)),
    (18446744073696150550, (16385, 7, 6, 7, 1, 9, 1, 1, 10, 9, 1)),
    (303480981358196432, (11, 1, 16387, 5, 2, 3, 9, 5)),
    (1029211505073147702, (16387, 8, 11, 11, 11, 8, 11, 1)),
)
DEAD_GROWTH = (
    ((0, 1), (), (2,)), ((3,), (), (4, 5)), ((4,), (), (3,)),
    ((5,), (), (3,)), ((3,), (1,), ()), ((2,), (), (1,)),
    ((6, 7), (3,), (8,)), ((8,), (), (6,)), ((7,), (), (9, 10)),
    ((9,), (), (7,)), ((10,), (), (7,)),
)


def exact_cycle(rows, values, horizon):
    # Keep the whole short literal trace. Independently verify that repeating
    # the consumed core repeats every guard and the exterior increments.
    consumed = {v for sources, _, _ in rows for v in sources}
    guards = {v for _, guards, _ in rows for v in guards}-consumed
    seen, state = {}, values
    for at in range(4096):
        key = (tuple(state[v] for v in sorted(consumed)),
               tuple(bool(state[v]) for v in sorted(guards)))
        previous = seen.get(key)
        if previous is not None:
            start, first = previous
            count, rest = divmod(horizon-at, at-start)
            following = tuple(value+count*(value-old) for value, old in zip(state, first))
            return literal(rows, following, rest, None).values
        seen[key] = at, state
        state = literal(rows, state, 1, None).values
    raise AssertionError('expected a short cycle')


class ScopedCycleTests(unittest.TestCase):
    def test_exact_rate_and_ladder_cycles(self):
        for pid, values in CASES:
            with self.subTest(pid=pid):
                rows = decode(pid, limits=L0)
                expected = exact_cycle(rows, values, HORIZON)
                plan = GenericPlan(rows, len(values))
                self.assertIn(plan.certificate().method, ('rate', 'ladder'))
                with patch.object(GenericPlan, '_run_abstract', side_effect=AssertionError('abstract fallback')):
                    for _ in range(2):
                        result = plan.run(values, HORIZON)
                        self.assertEqual((result.values, result.steps, result.status),
                                         (expected, HORIZON, 'UP_TO'))
                        self.assertEqual(result.stats['cycle_jumps'], 1)

    def test_native_rate_and_ladder_cycles(self):
        for pid, values in CASES:
            with self.subTest(pid=pid):
                rows = decode(pid, limits=L0)
                expected = exact_cycle(rows, values, HORIZON)
                output, _ = native(rows, values, HORIZON)
                self.assertEqual(output, (1, HORIZON, *expected))

    def test_declined_probe_preserves_discarded_growth(self):
        values = (HORIZON, 1, 0, 1, 0, 0, 1, 0, 0, 0, 0)
        expected = (0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0)
        plan = GenericPlan(DEAD_GROWTH, len(values))
        self.assertIn(plan.certificate().method, ('rate', 'ladder'))
        self.assertIsNone(plan._probe_cycle(values, HORIZON+1))
        self.assertEqual(plan.run(values, HORIZON+1).values, expected)
        result = plan.run(values, 128, 0)
        self.assertEqual((result.values, result.steps), (literal(DEAD_GROWTH, values, 128, 0).values, 128))

    def test_native_declined_probe_preserves_discarded_growth(self):
        values = (HORIZON, 1, 0, 1, 0, 0, 1, 0, 0, 0, 0)
        expected = (0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0)
        output, _ = native(DEAD_GROWTH, values, HORIZON+1)
        self.assertEqual(output, (1, HORIZON+1, *expected))

    def test_stop_does_not_take_state_probe(self):
        pid, values = CASES[1]
        rows = decode(pid, limits=L0)
        expected = literal(rows, values, 256, 1)
        plan = GenericPlan(rows, len(values))
        with patch.object(GenericPlan, '_probe_cycle', side_effect=AssertionError('state probe')):
            result = plan.run(values, HORIZON, 1)
        self.assertEqual((result.values, result.steps, result.first_zero),
                         (expected.values, expected.steps, expected.first_zero))

    def test_sqlite_reopens_in_both_engines(self):
        build = Path(__file__).resolve().parents[1]/'build'
        build.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=build) as folder:
            path = Path(folder)/'cycle.sqlite'
            pool = Pool()
            pid, values = CASES[0]
            rows = decode(pid, limits=L0)
            expected = exact_cycle(rows, values, HORIZON)
            self.assertEqual(pool.analyze(pid, L0).apply(values, HORIZON), expected)
            pool.save(path)
            with Native() as engine:
                engine.request('load '+str(path))
                root = engine.request(f'analyze {pid} 0 - - -')['id']
                output = engine.request(f'applyl0 {root} {HORIZON} {len(values)} '+' '.join(map(str, values)))
                self.assertEqual(tuple(output['values']), expected)
                engine.request('save '+str(path))
            self.assertEqual(Pool(path).analyze(pid, L0).apply(values, HORIZON), expected)


if __name__ == '__main__':
    unittest.main()
