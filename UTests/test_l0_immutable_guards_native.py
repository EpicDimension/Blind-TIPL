"""GMP checks for lazy immutable-guard branches and original-PC STOP."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from itertools import product
from random import Random
import unittest

from test_l0_calendar_progress import native_session, request
from test_l0_four import program
from test_l0_next import CROSSING, CROSSING_VALUES
from test_l0_total_regression import literal


def prepare(values):
    return 'G ' + ' '.join(map(str, values))


class ImmutableGuardsNative(unittest.TestCase):
    def test_ready_branch_keeps_the_short_never_proof(self):
        rows, width = program(18446744073707363266)
        values = (1 << 66, 1, 1, 3, 1 << 66, 1 << 66, 13, 1, 1, 13, 3)
        query = request(64, 0, 1, values)
        [cold] = native_session(rows, width, [query])
        admitted, hot = native_session(rows, width, [prepare(values), query])
        self.assertEqual(admitted['kind'], 1)
        self.assertEqual(cold[0], 2)
        self.assertEqual(hot, cold)

    def test_ready_branch_proves_never_with_polynomial_readers(self):
        # The composed history proof for the second word needs eleven passes;
        # the independently available invariant face needs ten.
        cases = ((18446744073676084539, (17, 3, 3, 0, 17, 3, 3, 0, 1 << 66, 0, 17, 13, 13), 1, 8),
                 (18446744073702157486, (2, 2, 17, 13, 1, 13, 1 << 66, 1 << 66, 0), 0, 11))
        horizons = (127, 257, 258, 259, 512, 1024, 4096, 1 << 96)
        for pid, values, stop, passes in cases:
            with self.subTest(pid=pid):
                rows, width = program(pid)
                recipe, before, *measured = native_session(rows, width, [
                    prepare(values), 'S', *(request(t, stop, 1, values) for t in horizons), 'S',
                ])
                *results, after = measured
                self.assertEqual(recipe['kind'], 3)
                self.assertEqual(results, [(2, t) for t in horizons])
                self.assertLessEqual(after['literal_passes']-before['literal_passes'], passes*len(horizons))

    def test_ready_branch_keeps_a_future_affine_stop_bounded(self):
        rows = (((0, 1), (3,), (2,)), ((2,), (), (0,)))
        date = (1 << 96)+3
        values = (1, date, 0, 1)
        early = (64, 257, 258, date-1)
        recipe, before, *measured = native_session(rows, 4, [
            prepare(values), 'S', *(request(t, 1, 1, values) for t in (*early, date, date+1)), 'S',
        ])
        *results, after = measured
        self.assertEqual(recipe['kind'], 1)
        self.assertEqual(results, [(1, t) for t in early]+[(0, date), (0, date)])
        self.assertLessEqual(after['literal_passes']-before['literal_passes'], 24)
        self.assertEqual(after['ledger_bytes'], before['ledger_bytes'])

    def test_ready_branch_proves_geometric_and_algebraic_absence(self):
        large = 1 << 66
        cases = ((18446744073706806229, (0, 2, 0, 2, 3, 0, 0, 2), 4),
                 (18446744073676557660, (1, 0, large, large, large, 3, large, 17, 3, large), 3))
        horizons = (257, 258, 512, (1 << 96)+3)
        for pid, values, stop in cases:
            with self.subTest(pid=pid):
                rows, width = program(pid)
                recipe, *results = native_session(rows, width, [
                    prepare(values), *(request(t, stop, 1, values) for t in horizons),
                ])
                self.assertEqual(recipe['kind'], 3)
                self.assertEqual([status for status, _ in results], [2]*len(horizons))

    def test_cold_fixed_state_needs_no_guard_branch(self):
        horizon = 1 << 32
        fixed = (0, 1, 2, 1, 1, 1, 0, 1, 0, 1, 1, 0)
        for pid, values in ((18446744073700254703, None),
                            (18446744073685081480, None),
                            (18446744073703028005, fixed)):
            with self.subTest(pid=pid):
                rows, width = program(pid)
                if values is None:
                    written = {v for sources, _, targets in rows for v in sources+targets}
                    guards = {v for _, conditions, _ in rows for v in conditions} - written
                    values = tuple(int(v in guards) for v in range(width))
                before, result, after = native_session(rows, width, [
                    'S', request(horizon, None, 0, values), 'S',
                ])
                self.assertEqual(result, (1, horizon, *values))
                for field in ('ledger_nodes', 'ledger_bytes', 'cache_bytes'):
                    self.assertEqual(after[field], before[field], field)
                if pid == 18446744073703028005:
                    before, result, after = native_session(rows, width, [
                        'S', request(horizon, 1, 1, values), 'S',
                    ])
                    self.assertEqual(result[0], 2)
                    for field in ('ledger_nodes', 'ledger_bytes', 'cache_bytes'):
                        self.assertEqual(after[field], before[field], field)

    def test_cold_long_trajectory_still_cooks_the_guard_branch(self):
        left, right, horizon = 19, 23, 40000
        temp_a, temp_b, source, transfer, count, guard = range(left+right, left+right+6)

        def ring(start, length, temp):
            last = start+length-1
            return (((last,), (), (temp,)),
                    *(((v,), (), (v+1,)) for v in reversed(range(start, last))),
                    ((temp,), (), (start,)))

        rows = (((0, left), (guard,), ()), *ring(0, left, temp_a), *ring(left, right, temp_b),
                ((source,), (0, left), (transfer,)), ((transfer,), (), (source, count)))
        width = left+right+6
        values = tuple(int(v in (0, left, source)) for v in range(width))
        expected = [0]*width
        expected[horizon % left] = expected[left+horizon % right] = expected[source] = 1
        expected[count] = horizon//(left*right)
        result, cold, ready = native_session(rows, width, [
            request(horizon, None, 0, values), 'S', prepare(values),
        ])
        self.assertEqual(result, (1, horizon, *expected))
        self.assertLess(cold['literal_passes'], 256)
        self.assertEqual(ready['kind'], 1)
        for field in ('ledger_nodes', 'ledger_bytes'):
            self.assertEqual(ready[field], cold[field], field)

    def test_equal_active_rows_share_the_gmp_branch(self):
        rows = ((CROSSING[0][0], (4, 5), CROSSING[0][2]), *CROSSING[1:])
        disabled = CROSSING_VALUES + (1, 0)
        enabled = CROSSING_VALUES + (1, 1)
        horizon = 1 << 4096
        first, alias, date, before, found, global_date, state = native_session(rows, 6, [
            prepare(CROSSING_VALUES + (0, 1)), prepare(disabled), prepare(enabled),
            request(7999, 1, 1, enabled), request(8000, 1, 1, enabled),
            request(0, 1, 2, enabled), request(horizon, None, 0, disabled),
        ])
        self.assertEqual((first['kind'], alias['kind'], date['kind']), (1, 1, 3))
        for field in ('ledger_nodes', 'ledger_bytes'):
            self.assertEqual(alias[field], first[field])
            self.assertGreater(date[field], first[field])
        self.assertEqual((before, found, global_date), ((1, 7999), (0, 8000), (0, 8000)))
        self.assertEqual(state, (1, horizon, *disabled))
        self.assertEqual(native_session(rows, 6, [prepare(enabled)], ledger=(0, 0))[0]['kind'], 0)

    def test_mutable_conditions_and_all_stop_coordinates(self):
        rows = (((0, 1), (2, 3), (4,)), ((4,), (5,), (2,)), ((2,), (), (0,)))
        rng = Random(3051)
        commands, expected = [], []
        for left, right in product((0, 1), repeat=2):
            commands.append(prepare((1, 1, 1, left, 1, right)))
            expected.append((None, None))
            for _ in range(4):
                values = (rng.randrange(30), rng.randrange(30), rng.randrange(30),
                          left, rng.randrange(30), right)
                for horizon in (0, 1, 17, 64, 257):
                    for stop in (None, *range(6)):
                        want = literal(rows, values, horizon, stop)
                        commands.append(request(horizon, stop, 0, values))
                        expected.append((0, want))
                        if stop is not None:
                            commands.append(request(horizon, stop, 1, values))
                            expected.append((1, want))
        for got, (mode, want) in zip(native_session(rows, 6, commands), expected, strict=True):
            if mode is None:
                self.assertEqual(got['kind'], 1)
            elif mode == 0:
                code, steps, *values = got
                self.assertEqual((tuple(values), steps, code == 0),
                                 (want.values, want.steps, want.first_zero is not None))
            else:
                code, date = got
                self.assertEqual(code == 0, want.first_zero is not None)
                if code == 0:
                    self.assertEqual(date, want.first_zero)
