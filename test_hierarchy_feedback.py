"""A child can write the state that determines the next clock payment."""

import json
from pathlib import Path
from random import Random
import subprocess
import sys
import tempfile
import unittest

from d0 import Pool
from pid import Call, Limits, decode, encode, translate
from test_d0_sqlite import BUILD, HERE, Native
from test_hierarchy import fixture, literal_hierarchy, native_query
from test_hierarchy_autonomous import copy
from test_hierarchy_clocks import Query, large_native, move, python_query


DRIFT = (((2, 3), (), (4, 5)), copy(4, 2, 6), move(5, 3))
VARIABLE = (Call(((0,), (), ()), DRIFT), move(6, 0), ((7,), (9,), (0, 8)), move(8, 7),
            ((9, 10), (), (11,)), move(11, 10))

GUARD_DEBIT = (((2, 3), (), (4, 5)), move(4, 3))
STOCK_DEBIT = (((10, 11), (), (12, 13)), move(12, 11))
CLIPPED = (Call(((0,), (2,), (1,)), GUARD_DEBIT), move(1, 8), Call(move(8, 9), STOCK_DEBIT),
           copy(5, 2, 0), copy(14, 0, 15), move(15, 14))

PHASE = (copy(2, 3, 8), move(3, 2), move(2, 4), move(5, 2), move(4, 5))
FIRST = (Call(move(0, 1), PHASE), move(1, 16), move(16, 0))
SECOND = (Call(move(8, 9), STOCK_DEBIT),)
ALTERNATING = (*FIRST, *SECOND)
REVERSED = (*SECOND, *FIRST)

NESTED = (Call(move(16, 17), VARIABLE), move(17, 18), move(18, 16))
REFILL = (Call(((0,), (2,), (1,)), GUARD_DEBIT), move(5, 0), ((6, 7), (), (2, 8)), move(8, 7))
QUADRATIC = (Call(move(16, 17), REFILL), move(17, 18), move(18, 16), copy(19, 16, 20), move(20, 19))
WIDE = decode(490819932444577)
RAMP = decode(164939872334971864430497)
COUPLED = (Call(move(0, 1), (((2, 3), (), (4, 5)), move(4, 3))),
           move(5, 0), copy(6, 0, 7), move(7, 6))
BRIDGE = (Call(move(0, 1), (
    ((2,), (9,), (3, 4)), move(4, 2), ((5, 6), (), (7, 8)), move(7, 6), ((13,), (5,), (14,)),
    ((9,), (13,), (12,)), ((10,), (13,), (9,)), ((11,), (13,), (10,)), ((12,), (13,), (11,)), move(14, 13),
)), move(3, 0))


def frontier_cases(n):
    for rate, raw, q in ((0, WIDE, n+3), (1, RAMP, 3)):
        def paid(t):
            return q*t+rate*t*(t-1)//2

        for residual in (1, q+rate*(n-1)-1):
            stock = paid(n-1)+residual
            entry = (q, 5, 1, 0, 0, stock, 1, 0, 11, 1, 0)

            def output(t):
                ticks = paid(t)
                spent = min(stock, ticks)
                return (q+rate*t, 5+ticks, 1, 0, 0, stock-spent, 1, 0, 11+spent, 1, 0)

            yield f'frontier_quota_{rate}_residual_{residual}', raw, entry, (
                Query(n-1, 5), Query(n-1, 5, output(n-1)), Query(n, 5, date=n),
                Query(n+1, 5, output(n), n), Query(n+1, None, output(n+1)),
            )

    raw = (*WIDE, ((0, 9), (), (10,)), move(10, 9))
    q, unit = n+10, 3
    ticks = q*n-n*(n-1)//2
    stock = unit*ticks-2
    entry = (q, 5, 1, 0, 0, stock, unit, 0, 11, 1, 0)
    hit = (q-n, 5+ticks, 1, 0, 0, 0, unit, 0, 11+stock, 1, 0)
    later = n+3
    out = (q-later, 5+q*later-later*(later-1)//2, 1, 0, 0, 0, unit, 0, 11+stock, 1, 0)
    yield 'frontier_quota_descends_with_partial_unit_debit', raw, entry, (
        Query(n-1, 5), Query(n, 5, date=n), Query(later, 5, hit, n), Query(later, None, out),
    )

    q = n+3
    stock = (q-1)*n
    raw = (*WIDE, copy(9, 5, 10), move(10, 9), copy(11, 13, 12), move(12, 11))
    entry = (q, 5, 1, 0, 0, stock, 1, 0, 11, 1, 0, 2, 0, 7)
    t = n+3
    out = (q, 5+q*t, 1, 0, 0, 1, 1, 0, 10+stock+t, 1, 0, 2, 0, 7+2*t)
    yield 'resumed_frontier_runs_suffix_and_independent_group_once', raw, entry, (
        Query(t, 5), Query(t, 5, out), Query(t, None, out),
    )

    raw = (*WIDE, move(8, 5), copy(9, 5, 10), move(10, 9))
    q = 3*n+3
    for unit, residual in ((1, 0), (3, 1)):
        # The last minimum branch changes inside every call. The suffix
        # moves the amount spent back into stock and adds a fixed unit.
        stock = unit*n+residual
        entry = (q, 5, 1, 0, 0, stock, unit, 0, 0, unit, 0)
        out = (q, 5+q*t, 1, 0, 0, stock+unit*t, unit, 0, 0, unit, 0)
        yield f'repeated_interior_frontier_with_residual_{residual}', raw, entry, (
            Query(t, 5), Query(t, 5, out), Query(t, None, out),
        )

    # The reserve still crosses twice inside every child, while the credit
    # counter integrates the increasing nominal quota.
    raw = (*raw, copy(11, 0, 12), move(12, 11))
    unit, stock = 3, 3*n+1
    entry = (q, 5, 1, 0, 0, stock, unit, 0, 0, unit, 0, 1, 0)
    out = (q+t, 5+q*t+t*(t-1)//2, 1, 0, 0, stock+unit*t, unit, 0, 0, unit, 0, 1, 0)
    yield 'repeated_interior_frontier_and_increasing_quota', raw, entry, (
        Query(t, 5), Query(t, 5, out), Query(t, None, out),
    )

    # This child feeds its next timer from the delta's actual transfer. Its
    # reserve is part of the feedback and cannot be removed from the clock.
    q = 4
    ticks = q*n+n*(n-1)//2
    stock = ticks-1
    entry = (q, 5, stock, 1, 0, 0, 1, 0)
    hit = (q+n-1, 5+ticks, 0, 1, 0, 0, 1, 0)
    out = (1, 5+ticks+q+n+1, 0, 1, 0, 0, 1, 0)
    yield 'quadratic_feedback_reserve_controls_the_next_payment', COUPLED, entry, (
        Query(n-1, 2), Query(n, 2, date=n), Query(n+3, 2, hit, n), Query(n+3, None, out),
    )

    rotor = (move(5, 8), move(6, 5), move(7, 6), move(8, 7))
    raw = (Call(move(0, 1), (*WIDE[0].body[:2], *rotor)), *RAMP[1:])
    entry = (2, 5, 1, 0, 0, 9, 0, 7, 0, 1, 0)
    ticks = 2*n+n*(n-1)//2
    ring = entry[5:8]
    ring = tuple(ring[(i+ticks) % 3] for i in range(3))
    out = (2+n, 5+ticks, 1, 0, 0, *ring, 0, 1, 0)
    yield 'quadratic_payments_skip_every_restorative_zero', raw, entry, (
        Query(n, 5), Query(n, 5, out), Query(n, None, out),
    )

    # The child starts rotating after the reserve empties. This suffix is
    # deliberately beyond a constant inner translation.
    q = n+9
    stock = q*(n-1)+1
    ring = (2, 3, 4)
    entry = (q, 5, 1, 0, 0, stock, 1, 0, 11, *ring, 0, 1, 0)

    def bridged(t):
        phase = q*(t-n+1)
        rotated = tuple(ring[(i+phase) % 3] for i in range(3))
        return (q, 5+q*t, 1, 0, 0, 0, 1, 0, 11+stock, *rotated, 0, 1, 0)

    yield 'forced_bridge_with_rotating_child_suffix', BRIDGE, entry, (
        Query(n-1, 5), Query(n, 5, date=n), Query(n+1, 5, bridged(n), n),
    )


def cases(n):
    # A real delta restores both sources and emits one per child pass.
    # The emitted total becomes the next timer, which gains one until stock falls.
    entry = (5, 0, 7, 1, 0, 0, 0, 1, 0, n, 1, 0)
    out = (5+n, *entry[1:9], 0, 1, 0)
    yield 'variable_feedback_with_large_child_translation', VARIABLE, entry, (
        Query(n-1, 9), Query(n+21, 9, date=n), Query(n+21, 9, out, n),
        Query(n+21, 0, out), Query(n+21, None, out),
    )

    # The first CALL stops at its guard on every pass and returns only two.
    # Its unused timer survives, and the second CALL sees that exact credit.
    entry = (n, 0, 2, 1, 0, 0, 0, 0, 0, 7, n, 1, 0, 3, 1, 0)
    date = (n+1)//2
    hit = (n+date, *entry[1:9], 7+2*date, 0, 1, 0, 3+n, 1, 0)
    out = (2*n, *entry[1:9], 7+2*n, 0, 1, 0, 3+n, 1, 0)
    yield 'guard_cut_returns_partial_credit_to_next_sibling', CLIPPED, entry, (
        Query(date-1, 10), Query(n, 10, date=date), Query(n, 10, hit, date),
        Query(n, 2), Query(n, 2, out), Query(n, None, out),
    )

    entry = (n+1, 0, n, 1, 0, 0, 0, 0, 0, 7, n*n, 1, 0, 3, 1, 0)
    hit = (2*n+1, *entry[1:9], 7+n*n, 0, 1, 0, 3+n*n, 1, 0)
    after = (2*n+18, *entry[1:9], 7+n*(n+17), 0, 1, 0, 3+n*n, 1, 0)
    yield 'large_interior_cut_replenishes_its_timer_and_sibling', CLIPPED, entry, (
        Query(n-1, 10), Query(n+17, 10, date=n), Query(n+17, 10, hit, n),
        Query(n+17, 2), Query(n+17, None, after),
    )

    entry = (1, 0, 1, 0, 0, 2, 0, 0, 0, 7, n, 1, 0, 3, 0, 0, 0)
    pairs, tail = divmod(n, 3)
    first_hit = 2*pairs+tail
    for reversed_order, raw in ((False, ALTERNATING), (True, REVERSED)):
        def state(t):
            complete = t-reversed_order
            paid = 3*(complete//2)+complete % 2
            x, y = (2, 1) if t % 2 else (1, 2)
            timer = (1 if t % 2 else 2) if reversed_order else 0
            spent = min(paid, n)
            return (1, 0, x, 0, 0, y, 0, 0, timer, 7+paid, n-spent, 1, 0, 3+spent, 0, 0, 0)

        date = first_hit+reversed_order
        name = 'later_sibling_pays_next_pass' if reversed_order else 'later_sibling_pays_this_pass'
        yield name, raw, entry, (
            Query(date-1, 10), Query(n+9, 10, date=date), Query(n+9, 10, state(date), date),
            Query(n+9, None, state(n+9)),
        )

    # Each root pass observes two passes of the feedback program. An odd
    # internal depletion date therefore rounds up to a visible boundary.
    stock = 2*n-1
    entry = (5, 0, 7, 1, 0, 0, 0, 1, 0, stock, 1, 0, 0, 0, 0, 0, 2, 0, 0)
    out = (5+stock, *entry[1:9], 0, *entry[10:])
    yield 'root_samples_a_nested_feedback_clock', NESTED, entry, (
        Query(n-1, 9), Query(n+21, 9, date=n), Query(n+21, 9, out, n),
    )

    before = 2*(n-1)+(n-1)*(n-2)//2
    stock = before+1
    entry = (5, 7, 1, 1, 0, 0, stock, 1, 0, 0, 0, 0, 0, 0, 0, 0, 2, 0, 0, 1, 0)
    out = (5, 8+stock, 0, 1, 0, 0, 0, 1, 0, *entry[9:16], 2+n, 0, 0, 1, 0)
    yield 'quadratic_parent_samples_a_guard_restored_by_feedback', QUADRATIC, entry, (
        Query(n-1, 2), Query(n+21, 2, date=n), Query(n+21, 2, out, n),
    )
    yield from frontier_cases(n)


def run_large_python(index):
    _, raw, entry, queries = tuple(cases(1 << 96))[index]
    pid, _, values, names = fixture(raw, entry)
    plan = Pool().analyze(pid)
    return [python_query(plan, values, q.horizon, None if q.stop is None else names.index(q.stop),
                         q.values is not None) for q in queries]


class FeedbackTests(unittest.TestCase):
    def assert_query(self, answer, query, names):
        if query.values is not None:
            self.assertEqual(tuple(answer['values']), tuple(query.values[v] for v in names))
            if query.stop is not None:
                self.assertEqual((answer['steps'], answer['first_zero'], answer['terminated']),
                                 (query.horizon if query.date is None else query.date,
                                  query.date, query.date is not None))
        elif query.date is not None:
            self.assertEqual((answer['status'], answer['steps']), ('FOUND', query.date))
        elif answer['status'] != 'NEVER':
            self.assertEqual((answer['status'], answer['steps']), ('UP_TO', query.horizon))

    def compare_large(self, native):
        for index, (name, raw, entry, queries) in enumerate(cases(1 << 96)):
            pid, _, values, names = fixture(raw, entry)
            with self.subTest(case=name):
                if native:
                    answers = large_native(pid, values, names, queries)
                else:
                    command = (sys.executable, '-B', '-c',
                               'import json,sys; from test_hierarchy_feedback import run_large_python; '
                               'print(json.dumps(run_large_python(int(sys.argv[1]))))', str(index))
                    result = subprocess.run(command, cwd=HERE, check=True, capture_output=True, text=True, timeout=15)
                    answers = json.loads(result.stdout)
                for answer, query in zip(answers, queries, strict=True):
                    self.assert_query(answer, query, names)
                    if query.values is None and query.date is None and any(
                            q.stop == query.stop and q.date is not None and q.date > query.horizon for q in queries):
                        self.assertEqual((answer['status'], answer['steps']), ('UP_TO', query.horizon))

    def test_python_large(self):
        self.compare_large(False)

    def test_native_large(self):
        self.compare_large(True)

    def compare_literal(self, native=None):
        random = Random(440169)
        pool = Pool()
        for label, raw, example, _ in cases(23):
            pid, tree, _, names = fixture(raw, example)
            plan = pool.analyze(pid)
            ident = None if native is None else native.request(f'analyze {pid}')['id']
            entries = [tuple(min(7, value) for value in example)]
            for _ in range(3):
                initial = [random.randrange(4) for _ in example]
                if raw in (VARIABLE, NESTED):
                    initial[3:6] = 1, 0, 0
                elif label.startswith(('frontier_quota', 'resumed_frontier', 'repeated_interior',
                                       'quadratic_payments', 'forced_bridge')):
                    initial[2:5] = 1, 0, 0
                entries.append(tuple(initial))
            for initial in entries:
                values = tuple(initial[v] for v in names)
                state, eventual = values, set()
                for _ in range(74):
                    eventual.update(v for v, value in enumerate(state) if not value)
                    state = literal_hierarchy(tree, state, 1)[0]
                for horizon in (0, 1, 4, 21, 67):
                    for stop in (None, *range(len(names))):
                        with self.subTest(pid=pid, initial=initial, horizon=horizon, stop=stop):
                            expected = literal_hierarchy(tree, values, horizon, stop)
                            if native is None:
                                answer = python_query(plan, values, horizon, stop, True)
                            else:
                                mode = 'applyl0' if stop is None else 'evaluatel0'
                                answer = native_query(native, mode, ident, values, horizon, stop)
                            self.assertEqual(tuple(answer['values']), expected[0])
                            if stop is not None:
                                self.assertEqual((answer['steps'], answer['first_zero'], answer['terminated']),
                                                 expected[1:])
                                date = (python_query(plan, values, horizon, stop, False) if native is None else
                                        native_query(native, 'firstzerountil', ident, values, horizon, stop))
                                self.assert_query(date, Query(horizon, stop, date=expected[2]), names)
                                if date['status'] == 'NEVER':
                                    self.assertNotIn(stop, eventual)

    def test_python_literal(self):
        self.compare_literal()

    def test_native_literal(self):
        with Native() as native:
            self.compare_literal(native)

    def test_certified_prefix_replays_exactly_one_root_pass(self):
        from hierarchy import _GroupRun, _drive, _tape
        from hierarchy_feedback_ray import feedback_ray

        horizon = 1 << 96
        _, raw, entry, _ = next(case for case in frontier_cases(horizon) if case[1] is BRIDGE)
        pid, _, values, names = fixture(raw, entry)
        part = Pool().analyze(pid).parts[0]
        word = part.word
        tape = word._hierarchy = _tape(word.program)
        group, = tape[0].groups
        state = [values[v] for v in part.local_to_global]
        stock = part.local_to_global.index(names.index(5))
        timer = part.local_to_global.index(names.index(0))
        boundaries = []

        def exact_pass(values):
            boundaries.append((values[timer], values[stock]))
            _drive(tape, word, values, _GroupRun(group, values, 1, None, False))

        answer = feedback_ray(word, group, state, horizon+1, stock, False, exact_pass)
        self.assertEqual(answer, (horizon, True, False))
        self.assertEqual(boundaries, [(horizon+9, 1)])

    def test_limited_numbering_and_sqlite(self):
        _, raw, entry, _ = next(case for case in cases(521) if case[0] == 'later_sibling_pays_this_pass')
        pid, tree, values, names = fixture(raw, entry)
        limits = Limits(1, None, None, 2)
        constrained, local_names = encode(raw, limits=limits, index_to_name=True)
        self.assertEqual((translate(constrained, source=limits), local_names), (pid, names))
        horizon, stop = 1024, names.index(10)
        expected = literal_hierarchy(tree, values, horizon, stop)
        pool = Pool()
        plan = pool.analyze(constrained, limits=limits)
        answer = plan.evaluate(values, horizon, stop_variable=stop)
        self.assertEqual((answer.values, answer.steps, answer.first_zero, answer.terminated), expected)
        with Native() as native, tempfile.TemporaryDirectory(dir=BUILD) as folder:
            py = Path(folder)/'python.sqlite3'
            cpp = Path(folder)/'gmp.sqlite3'
            pool.save(py)
            native.request('load '+json.dumps(py.as_posix()))
            ident = native.request(f'analyze {constrained} 1 - - 2')['id']
            result = native_query(native, 'evaluatel0', ident, values, horizon, stop)
            self.assertEqual((tuple(result['values']), result['steps'], result['first_zero'], result['terminated']),
                             expected)
            native.request('save '+json.dumps(cpp.as_posix()))
            restored = Pool().load(cpp).analyze(constrained, limits=limits)
            self.assertEqual(restored.evaluate(values, horizon, stop_variable=stop), answer)


if __name__ == '__main__':
    unittest.main()
