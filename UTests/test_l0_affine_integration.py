"""Public L0 affine-geometric readers and the portable v7 recipe."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from d0 import Pool
from l0_generic import GenericPlan
from l0_words import Ledger
from native_test_paths import BUILD
from test_d0_sqlite import Native
from test_l0_calendar_progress import native_session, request
from test_l0_four import L0, program
from test_l0_generic_wire import native as native_wire
from test_l0_total_regression import literal


LARGE = 1 << 65
CASES = (
    (18446744073676038865, 1, (1, 5, 1, 2, 89, LARGE, LARGE, 0, 89)),
    (18446744073676094267, 2, (0, LARGE, 0, 2, 0, LARGE, 0, 2, 5, 0)),
    (18446744073676230929, 3, (89, 89, 3, 3, 1, LARGE, 89, LARGE, 89)),
    (18446744073677729217, 1, (1, 0, 0, 1, 2, LARGE, 5, 0, 5, 89)),
)


def queries(rows, values):
    for entry in (values, tuple(v % 7 for v in range(len(values)))):
        for horizon in (1, 65, 257):
            for stop in (None, *range(len(values))):
                yield entry, horizon, stop, literal(rows, entry, horizon, stop)


def long_crossing(m):
    # Before the exit the two banks double, and the cumulative subtraction
    # from the first variable after k passes is 2**(k-1).
    a = 1 << m
    return (a, 0, 0, 1, 0, (m+2)*a, 0, 0, 0), (0, 0, a, a, 2*a-1, 3*a-1, 0, 0, 0)


def fixed_suffix(rows, values):
    state = literal(rows, values, 257).values
    assert literal(rows, state, 1).values == state
    return state


class AffineIntegration(unittest.TestCase):
    def test_states_and_all_stop_dates(self):
        for pid, depth, values in CASES:
            with self.subTest(pid=pid):
                rows, width = program(pid)
                plan = GenericPlan(rows, width, ledger=Ledger())
                self.assertEqual(plan.prepare_next(), 3)
                self.assertEqual((plan.next_stage, plan.next_depth), (5, depth))
                state = plan._next.try_full(values, 257)
                self.assertIsNotNone(state)
                self.assertGreater(state.stats['jumped_passes'], 0)
                for entry, horizon, stop, expected in queries(rows, values):
                    got = plan.run(entry, horizon, stop)
                    self.assertEqual((got.values, got.steps, got.first_zero),
                                     (expected.values, expected.steps, expected.first_zero))
                    if stop is not None:
                        date = plan.run_bounded(entry, horizon, stop)
                        self.assertEqual(date.status == 'FOUND', expected.first_zero is not None)
                        if date.status == 'FOUND':
                            self.assertEqual(date.steps, expected.first_zero)
                for stop in range(width):
                    expected = literal(rows, values, 257, stop).first_zero
                    date = plan.first_zero_global(values, stop)
                    self.assertEqual(date.status, 'NEVER' if expected is None else 'FOUND')
                    if expected is not None:
                        self.assertEqual(date.steps, expected)

    def test_large_crossing_and_output_budget(self):
        m, horizon = 5000, 1 << 1024
        rows, width = program(CASES[0][0])
        values, expected = long_crossing(m)
        plan = GenericPlan(rows, width)
        self.assertEqual(plan.prepare_next(5, 1), 3)
        self.assertEqual(plan.run_bounded(values, m, 0).status, 'UP_TO')
        self.assertEqual(plan.run_bounded(values, horizon, 0).steps, m+1)
        self.assertEqual(plan.first_zero_global(values, 0).steps, m+1)
        actual = plan.run(values, horizon, 0)
        self.assertEqual((actual.steps, actual.first_zero, actual.values), (m+1, m+1, expected))
        self.assertGreater(plan._next.try_full(values, m+1, 0).stats['jumped_passes'], m-10)

        pid, depth, values = CASES[2]
        rows, width = program(pid)
        plan = GenericPlan(rows, width)
        self.assertEqual(plan.prepare_next(5, depth), 3)
        expected = fixed_suffix(rows, values)
        self.assertEqual(plan.run(values, horizon).values, expected)
        self.assertEqual(plan._next.try_full(expected, horizon).stats['linear_short_cycles'], 1)

        pid, depth, values = CASES[-1]
        rows, width = program(pid)
        plan = GenericPlan(rows, width)
        self.assertEqual(plan.prepare_next(5, depth), 3)
        self.assertIsNone(plan._next.try_full(values, horizon))
        self.assertNotEqual(plan.run_bounded(values, horizon, 0).status, 'FOUND')
        self.assertEqual(plan.first_zero_global(values, 0).status, 'NEVER')


class AffineIntegrationNative(unittest.TestCase):
    def test_states_stop_and_wire(self):
        for pid, depth, values in CASES:
            with self.subTest(pid=pid):
                rows, width = program(pid)
                cases = list(queries(rows, values))
                dates = [(v, literal(rows, values, 257, v).first_zero) for v in range(width)]
                commands = ['N 0 0']
                commands.extend(request(t, stop, 0, entry) for entry, t, stop, _ in cases)
                commands.extend(request(t, stop, 1, entry) for entry, t, stop, _ in cases if stop is not None)
                commands.extend(request(0, v, 2, values) for v, _ in dates)
                admitted, *responses = native_session(rows, width, commands)
                self.assertEqual((admitted['stage'], admitted['depth'], admitted['kind']), (5, depth, 3))
                out = iter(responses)
                for _, _, _, expected in cases:
                    state = next(out)
                    self.assertEqual(state[1:], (expected.steps, *expected.values))
                    self.assertEqual(state[0] == 0, expected.first_zero is not None)
                for _, _, stop, expected in cases:
                    if stop is not None:
                        date = next(out)
                        self.assertEqual(date[0] == 0, expected.first_zero is not None)
                        if date[0] == 0:
                            self.assertEqual(date[1], expected.first_zero)
                for _, expected in dates:
                    actual = next(out)
                    self.assertEqual(actual[0], 2 if expected is None else 0)
                    if expected is not None:
                        self.assertEqual(actual[1], expected)

                plan = GenericPlan(rows, width)
                self.assertEqual(plan.prepare_next(5, depth), 3)
                saved = plan.export()
                actual, snapshot = native_wire(rows, values, 257, None, saved)
                expected = literal(rows, values, 257)
                self.assertEqual(actual[1:], (expected.steps, *expected.values))
                self.assertEqual((snapshot[0], snapshot[-1]), (7, (5, depth, 3)))
                restored = GenericPlan.restore(rows, width, snapshot)
                self.assertEqual(restored.run(values, 257).values, expected.values)

    def test_large_crossing_and_terminal_dates(self):
        m, horizon = 5000, 1 << 1024
        rows, width = program(CASES[0][0])
        values, expected = long_crossing(m)
        admitted, state, before, bounded, global_date = native_session(rows, width, (
            'N 5 1', request(horizon, 0, 0, values), request(m, 0, 1, values),
            request(horizon, 0, 1, values), request(0, 0, 2, values)))
        self.assertEqual(admitted['kind'], 3)
        self.assertEqual(state, (0, m+1, *expected))
        self.assertEqual((before, bounded, global_date), ((1, m), (0, m+1), (0, m+1)))

        pid, depth, values = CASES[2]
        rows, width = program(pid)
        admitted, state = native_session(rows, width, (f'N 5 {depth}', request(horizon, None, 0, values)))
        self.assertEqual(admitted['kind'], 3)
        self.assertEqual(state, (1, horizon, *fixed_suffix(rows, values)))

        pid, depth, values = CASES[-1]
        rows, width = program(pid)
        admitted, bounded, global_date = native_session(rows, width, (
            f'N 5 {depth}', request(horizon, 0, 1, values), request(0, 0, 2, values)))
        self.assertEqual(admitted['kind'], 3)
        self.assertNotEqual(bounded[0], 0)
        self.assertEqual(global_date[0], 2)

    def test_sqlite_cross_reopen(self):
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD) as temporary:
            python_db = Path(temporary)/'python.sqlite3'
            native_db = Path(temporary)/'gmp.sqlite3'
            pool = Pool()
            for pid, depth, _ in CASES:
                part, = pool.analyze(pid, L0).parts
                self.assertEqual(part.word.generic().prepare_next(5, depth), 3)
            pool.save(python_db)
            with Native() as native:
                native.request(f'load {python_db}')
                for pid, _, values in CASES:
                    rows, width = program(pid)
                    identifier = native.request(f'analyze {pid} 0 - - -')['id']
                    stop = next(v for v, value in enumerate(values)
                                if value and literal(rows, values, 257, v).first_zero is not None)
                    expected = literal(rows, values, 257, stop)
                    args = ' '.join(map(str, values))
                    actual = native.request(f'evaluatel0 {identifier} 257 {stop} {width} {args}')
                    self.assertEqual((tuple(actual['values']), actual['steps'], actual['first_zero']),
                                     (expected.values, expected.steps, expected.first_zero))
                    actual = native.request(f'firstzeroglobal {identifier} {stop} {width} {args}')
                    self.assertEqual((actual['status'], actual['steps']), ('FOUND', expected.first_zero))
                native.request(f'save {python_db}')
                native.request(f'save {native_db}')
            for db in (python_db, native_db):
                restored = Pool(db)
                for pid, depth, values in CASES:
                    part, = restored.analyze(pid, L0).parts
                    plan = part.word.generic()
                    self.assertEqual(plan.export()[-1], (5, depth, 3))
                    expected = literal(part.word.program, values, 257)
                    self.assertEqual(plan.run(values, 257).values, expected.values)


if __name__ == '__main__':
    unittest.main()
