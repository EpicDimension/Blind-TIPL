"""Ordered D0 payments preserve guard clipping and complete root boundaries."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import unittest
from unittest.mock import patch

from d0 import Pool
from d0_small_power import LIMIT_ERROR, numeric_budget
from hierarchy import _tape
import hierarchy_payments
from hierarchy_payments import run
from pid import Call, decode
from test_d0_sqlite import Native
from test_hierarchy import fixture, literal_hierarchy_queries, native_query
from test_hierarchy_clocks import Query, large_native, move, python_query, run_large_python_batch


HUGE = (1 << 96)+19
SWAP = (move(2, 4), move(3, 2), move(4, 3))
RING_PID = 404869981285672165
RING_ENTRY = (16385, 0, 2, 0, 1, 1, 0)


def ring_state(timer, horizon):
    # Odd payments swap the two positive coordinates. Every root pass adds one
    # to the second coordinate after the child returns.
    if timer & 1:
        pairs, odd = divmod(horizon, 2)
        left, right = (1+pairs, 3+pairs) if odd else (2+pairs, 1+pairs)
    else:
        left, right = 2, 1+horizon
    return timer, 0, left, 0, right, 1, 0


def siblings(reverse):
    rotate = (Call(move(0, 1), SWAP), move(1, 0))
    # The guard disappears inside this child after its first pass. Its stock
    # is restored by the parent only if the timer has a positive residual.
    clipped = (Call(((5,), (7,), (6,)), (((7,), (), (8, 2)),)),
               ((8,), (5,), (7, 9)), move(6, 5))
    raw = clipped+rotate if reverse else rotate+clipped
    return fixture(raw, (171, 4, 1, 0, 0, 3, 2, 1, 0, 0))


def sibling_state(reverse, elapsed):
    pairs, odd = divmod(elapsed, 2)
    if reverse and odd:
        x, y = pairs, pairs+2
    else:
        x, y = pairs+1, pairs+odd
    return 175, 0, x, y, 0, 5, 0, 1, 0, elapsed


def queries(reverse):
    date = 1 if reverse else None
    return (
        Query(HUGE, None, sibling_state(reverse, HUGE)),
        Query(HUGE, 2, sibling_state(reverse, date or HUGE), date),
        Query(HUGE, 2, date=date),
        Query(HUGE+1, None, sibling_state(reverse, HUGE+1)),
    )


def run_large_python(index):
    pid, _, values, names = siblings(bool(index))
    plan = Pool().analyze(pid)
    return [python_query(plan, values, query.horizon,
                         None if query.stop is None else names.index(query.stop), query.values is not None)
            for query in queries(bool(index))]


def wrapped_siblings(reverse, clipped=False):
    _, body, values, child_names = siblings(reverse)
    width = len(values)
    observed = child_names.index(2) if clipped else width
    header = (width,), (observed,) if clipped else (), (width+1,)
    pid, _, entry, names = fixture((Call(header, body),), (*values, HUGE, 0))
    paid = 1 if clipped else HUGE
    state = sibling_state(reverse, paid)
    expected = (*tuple(state[i] for i in child_names), HUGE-paid, paid)
    requested = (Query(1, None, expected), Query(1, observed, expected, 1))
    return pid, entry, names, requested


def run_wrapped_python(index):
    pid, values, names, requested = wrapped_siblings(bool(index), index == 2)
    plan = Pool().analyze(pid)
    return [python_query(plan, values, q.horizon, None if q.stop is None else names.index(q.stop), True)
            for q in requested]


class OrderedPaymentsTests(unittest.TestCase):
    def test_recent_calendar_and_operator_survive_a_third_request(self):
        steps = 1 << 20
        entries = tuple((RING_ENTRY[0]+increment, *RING_ENTRY[1:]) for increment in (0, 1, 0, 2, 0))
        with patch('hierarchy_payments._schedule', wraps=hierarchy_payments._schedule) as schedule:
            plan = Pool().analyze(RING_PID)
            for state in entries:
                self.assertEqual(plan.apply(state, steps), ring_state(state[0], steps))
            self.assertEqual(schedule.call_count, 3)

        with patch('hierarchy_payments._operator', wraps=hierarchy_payments._operator) as operator:
            plan = Pool().analyze(RING_PID)
            for span in (steps, steps+1, steps, steps+2, steps):
                self.assertEqual(plan.apply(RING_ENTRY, span), ring_state(RING_ENTRY[0], span))
            self.assertEqual(operator.call_count, 3)

    def assert_queries(self, requested, names, answers):
        for query, result in zip(requested, answers, strict=True):
            if query.values is None:
                if query.date is not None:
                    self.assertEqual((result['status'], result['steps']), ('FOUND', query.date))
                else:
                    self.assertIn(result['status'], ('NEVER', 'UP_TO'))
                    if result['status'] == 'UP_TO':
                        self.assertEqual(result['steps'], query.horizon)
                continue
            self.assertEqual(tuple(result['values']), tuple(query.values[v] for v in names))
            if query.stop is not None:
                elapsed = query.horizon if query.date is None else query.date
                self.assertEqual((result['steps'], result['first_zero'], result['terminated']),
                                 (elapsed, query.date, query.date is not None))

    def test_siblings_match_literal_at_root_boundaries(self):
        for reverse in (False, True):
            pid, tree, values, _ = siblings(reverse)
            check = literal_hierarchy_queries(tree, values, (0, 1, 2, 64))
            plan = Pool().analyze(pid)
            for horizon in (0, 1, 2, 64):
                for observer in (None, *range(len(values))):
                    with self.subTest(reverse=reverse, horizon=horizon, observer=observer):
                        expected = check(horizon, observer)
                        got = plan.evaluate(values, horizon, stop_variable=observer)
                        self.assertEqual((got.values, got.steps, got.first_zero, got.terminated), expected)

    def test_python_large_clipped_siblings(self):
        answer = run_large_python_batch(__name__, 'run_large_python', 2)
        for index in range(2):
            _, _, _, names = siblings(bool(index))
            self.assert_queries(queries(bool(index)), names, answer(index))

    def test_native_large_clipped_siblings(self):
        for reverse in (False, True):
            pid, _, values, names = siblings(reverse)
            requested = queries(reverse)
            self.assert_queries(requested, names, large_native(pid, values, names, requested, test=self))

    def test_native_growing_calendar_keeps_exact_phases_and_stop(self):
        pid = 6372816320789530889501
        entry = (1, 386, 2, 3, 1, 2, 3, 1, 2, 3, 1)
        literal = literal_hierarchy_queries(decode(pid), entry, range(1, 9))
        cycle = tuple(literal(t)[0] for t in range(1, 5))
        # The readers and guard supports repeat. Only three additive outputs
        # gain mass, and each increases by the same amount per four passes.
        drift = (0, 0, 780, 0, 0, 1560, 0, 1560, 0, 0, 0)
        for phase, state in enumerate(cycle):
            self.assertEqual(literal(5+phase)[0], tuple(a+b for a, b in zip(state, drift)))

        def state_at(horizon):
            turns, phase = divmod(horizon-1, len(cycle))
            return tuple(a+turns*b for a, b in zip(cycle[phase], drift))

        requested = tuple(Query(t, None, state_at(t)) for t in
                          (512, 513, 65535, 65536, (1 << 63)+1, 1 << 96, (1 << 96)+1, 512))
        requested += (Query(HUGE, 1, cycle[0], 1), Query(HUGE, 3, cycle[1], 2),
                      Query(HUGE, 3, date=2), Query(HUGE, 4, state_at(HUGE)))
        names = tuple(range(len(entry)))
        self.assert_queries(requested, names, large_native(pid, entry, names, requested, test=self))

    def test_native_calendar_keeps_binary_powers_for_a_rotation(self):
        literal = literal_hierarchy_queries(decode(RING_PID), RING_ENTRY, (1, 2, 3))
        for horizon in (1, 2, 3):
            self.assertEqual(ring_state(RING_ENTRY[0], horizon), literal(horizon)[0])
        requested = tuple(Query(t, None, ring_state(RING_ENTRY[0], t)) for t in (64, 513, HUGE, HUGE+1))
        names = tuple(range(len(RING_ENTRY)))
        self.assert_queries(requested, names, large_native(RING_PID, RING_ENTRY, names, requested, test=self))

    def test_native_counted_payments_at_the_word_boundary(self):
        names = tuple(range(len(RING_ENTRY)))
        for timer in ((1 << 64)-1, 1 << 64, (1 << 64)+1):
            with self.subTest(timer=timer):
                values = (timer, *RING_ENTRY[1:])
                requested = (Query(513, None, ring_state(timer, 513)),
                             Query(HUGE, 2, ring_state(timer, HUGE)),
                             Query(513, None, ring_state(timer, 513)))
                self.assert_queries(requested, names, large_native(RING_PID, values, names, requested, test=self))

    def test_native_short_payment_with_a_wide_residual(self):
        pid, _, values, names = siblings(False)
        for timer in (1 << 64, (1 << 64)+1):
            with self.subTest(timer=timer):
                # The child pays one. Its residual straddles the 64-bit limit.
                entry = tuple(timer if v == 5 else 0 if v == 6 else x for v, x in zip(names, values, strict=True))
                expected = list(sibling_state(False, HUGE))
                expected[5] = timer
                requested = (Query(HUGE, None, tuple(expected)), Query(HUGE, 5, tuple(expected)))
                self.assert_queries(requested, names, large_native(pid, entry, names, requested, test=self))

    def test_native_wide_payment_without_a_counter(self):
        call, _, *tail = decode(RING_PID)
        uncounted = Call(((0,), (), ()), call.body)
        pid, _, values, names = fixture((uncounted, *tail), ((1 << 96)+1, *RING_ENTRY[1:]))
        expected = (0, 0, 1, 0, 2+HUGE, 1, 0)
        stopped = (0, 0, 1, 0, 3, 1, 0)
        requested = (Query(HUGE, None, expected), Query(HUGE, 0, stopped, 1), Query(HUGE, 0, date=1))
        self.assert_queries(requested, names, large_native(pid, values, names, requested, test=self))

    def test_native_stop_precedes_the_first_wide_payment(self):
        timer = (1 << 96)+RING_ENTRY[0]
        pid, tree, values, names = fixture((*decode(RING_PID), move(7, 0)), (*RING_ENTRY, 1 << 96))
        stopped = (*ring_state(timer, 1), 0)
        ordered = tuple(stopped[v] for v in names)
        self.assertEqual(literal_hierarchy_queries(tree, values, (1,))(1, names.index(7)), (ordered, 1, 1, True))
        # Keep the complete calendar resident before observing variable 7.
        requested = (Query(65536, None, (*ring_state(timer, 65536), 0)),
                     Query(65536, 7, stopped, 1), Query(65536, 7, date=1))
        self.assert_queries(requested, names, large_native(pid, values, names, requested, test=self))

    def test_native_wide_payment_erased_before_the_root_boundary(self):
        call, _, *tail = decode(RING_PID)
        raw = (move(7, 0), move(8, 0), call, ((1,), (), ()), *tail)
        pid, _, values, names = fixture(raw, (0, *RING_ENTRY[1:], (1 << 64)-1, 1))
        horizon = 65536
        # The two inputs fit in 64 bits. The timer and then its counter hold
        # 2^64 during the first pass, but are both zero at its boundary.
        with Native('--in-process', '--max-bits', '64') as native:
            identifier = native.request(f'analyze {pid}')['id']
            command = ' '.join(map(str, ('applyl0', identifier, horizon, len(values), *values)))
            self.assertEqual(native.request(command, allow_error=True), {'error': LIMIT_ERROR})
            date = native_query(native, 'firstzerountil', identifier, values, horizon, names.index(7))
            self.assertEqual((date['status'], date['steps']), ('FOUND', 1))
        with Native('--in-process', '--max-bits', '65') as native:
            identifier = native.request(f'analyze {pid}')['id']
            expected = (0, 0, 2, 0, 1+horizon, 1, 0, 0, 0)
            state = native_query(native, 'applyl0', identifier, values, horizon)
            self.assertEqual(tuple(state['values']), tuple(expected[v] for v in names))

    def test_payments_inside_a_single_root_call(self):
        answer = run_large_python_batch(__name__, 'run_wrapped_python', 3)
        for index in range(3):
            pid, values, names, requested = wrapped_siblings(bool(index), index == 2)
            self.assert_queries(requested, names, answer(index))
            self.assert_queries(requested, names, large_native(pid, values, names, requested, test=self))

    def test_numeric_peak_covers_a_transient_erasure_and_date_is_exact(self):
        # The first root pass briefly produces 256, then erases the coordinate.
        raw = (Call(move(0, 1), SWAP), move(1, 0), ((2,), (), (3, 5)),
               ((3,), (), ()), move(5, 2))
        pid, tree, values, names = fixture(raw, (171, 4, 128, 128, 0, 0))
        check = literal_hierarchy_queries(tree, values, (64,))
        pool = Pool()
        part, = pool.analyze(pid).parts
        word, mapping = part.word, part.local_to_global
        group, = _tape(word.program)[0].groups
        entry = [values[v] for v in mapping]
        state = entry.copy()
        expected, *_ = check(64)
        self.assertEqual(run(word, group, state, 64, None, False, None), (64, False, False))
        self.assertEqual(tuple(state), tuple(expected[v] for v in mapping))
        stop = mapping.index(names.index(2))
        self.assertEqual(check(64, names.index(2))[2], 2)
        with numeric_budget(8):
            state[:] = entry
            self.assertIsNone(run(word, group, state, 64, None, False, None))
            self.assertEqual(state, entry)
            self.assertEqual(run(word, group, state, 64, stop, True, None), (2, True, False))

    def test_native_linear_power_accounts_for_a_growing_erased_peak(self):
        child = Call(move(0, 1), (((2,), (), (3, 4)), move(3, 2)))
        raw = (child, move(1, 0), ((4,), (), (5, 6)), ((6,), (), (4, 5)),
               ((2,), (), (3, 5)), move(3, 2), ((5,), (), ()))
        pid, tree, entry, names = fixture(raw, (129, 0, 0, 1, 1, 0, 0))
        literal = literal_hierarchy_queries(tree, entry, (127, 128))
        # At boundary 128 even the sum of the output fits in 15 bits.
        # Before erasure, coordinate 5 grows to twice coordinate 4 plus one.
        earlier, later = literal(127)[0], literal(128)[0]
        self.assertLess(sum(later), 1 << 15)
        self.assertEqual(2*earlier[names.index(4)]+1, (1 << 15)-1)
        self.assertGreaterEqual(2*later[names.index(4)]+1, 1 << 15)
        with Native('--in-process', '--max-bits', '15') as native:
            ident = native.request(f'analyze {pid}')['id']
            self.assertEqual(tuple(native_query(native, 'applyl0', ident, entry, 127)['values']), earlier)
            command = ' '.join(map(str, ('applyl0', ident, 128, len(entry), *entry)))
            self.assertEqual(native.request(command, allow_error=True), {'error': LIMIT_ERROR})
            date = native_query(native, 'firstzerountil', ident, entry, 128, names.index(3))
            self.assertEqual((date['status'], date['steps']), ('FOUND', 1))
        with Native('--in-process', '--max-bits', '16') as native:
            ident = native.request(f'analyze {pid}')['id']
            self.assertEqual(tuple(native_query(native, 'applyl0', ident, entry, 128)['values']), later)
