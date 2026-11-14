"""Composition observes only root boundaries and keeps the original CALL order."""

import json
from pathlib import Path
from random import Random
import subprocess
import sys
import tempfile
import unittest

from d0 import Pool
from pid import Call, Limits, encode, translate
from test_d0_sqlite import BUILD, HERE, Native
from test_hierarchy import fixture, literal_hierarchy, native_query
from test_hierarchy_autonomous import copy
from test_hierarchy_clocks import Query, large_native, move, python_query


def chained(second):
    debit = (((9, 10), (), (11, 12)), move(11, 10))
    return (((0, 1), (), (2, 3)), Call(move(2, 5), debit), copy(5, 6, 7),
            Call(move(6, 8), debit if second is None else second), move(3, 4), move(4, 1))


def ordered(quantum_changes):
    left = (move(8, 11), move(9, 8), move(11, 9))
    right = (((8, 13), (), (12, 14)), move(14, 13), move(10, 8), move(12, 10),
             ((15, 16), (), (17, 18)), move(17, 16))
    parent = (copy(0, 2, 3), move(3, 0), Call(move(2, 4), left), move(4, 5),
              Call(move(5, 6), right))
    return (*parent, move(0, 7), move(1, 0), move(7, 1)) if quantum_changes else parent


def outer(body):
    return Call(move(0, 1), body), move(1, 2), move(2, 0), copy(3, 0, 4), move(4, 3)


def nested_rotary():
    swap = (((8, 10), (), (11, 12)), move(12, 10), move(9, 8), move(11, 9),
            copy(10, 13, 14), move(13, 10))
    return outer((Call(move(5, 6), swap), move(6, 7), move(7, 5)))


def cases(n):
    # Credit from the first CALL changes the second timer in the same pass.
    entry = (2*n, 3, 0, 0, 0, 2, 5, 11, 7, n, 1, 0, 13)
    date = (n-7+5)//6
    paid = 3*date
    hit = (2*n-paid, 3, 0, 0, 0, 0, 0, 13+paid, 14+paid, 0, 1, 0, 13+n)
    end = (0, 3, 0, 0, 0, 0, 0, 13+2*n, 14+2*n, 0, 1, 0, 13+n)
    yield 'same_delta_body_with_chained_credit', chained(None), entry, (
        Query(date-1, 9), Query(n, 9, date=date), Query(n, 9, hit, date), Query(n, None, end),
    )

    # These bodies only share a write-only output. They each see their own clock.
    second = (copy(13, 14, 12), move(14, 13))
    date = (n+2)//3
    paid = 3*date
    hit = (2*n-paid, 3, 0, 0, 0, 0, 0, 13+paid, 14+paid, 0, 1, 0, 13+n+2*(paid+7), 2, 0)
    end = (0, 3, 0, 0, 0, 0, 0, 13+2*n, 14+2*n, 0, 1, 0, 13+n+2*(2*n+7), 2, 0)
    yield 'different_bodies_share_only_emission', chained(second), (*entry, 2, 0), (
        Query(date-1, 9), Query(n, 9, date=date), Query(n, 9, hit, date), Query(n, None, end),
    )

    # The bodies do not commute. After the left CALL, x is zero on pass 1,
    # but the right CALL restores it before the root observes that pass.
    ring = (1, 0, 1)
    for alternates in (False, True):
        entry = (1, 2, 0, 0, 0, 0, 5, 0, *ring, 0, 0, 1, 0, n+1, 1, 0, 7)

        def output(t):
            passes = (t+1)//2 if alternates else t
            ticks = 3*(t//2)+(t%2) if alternates else t
            fuel = min(n+1, ticks)
            a, b = (2, 1) if alternates and t % 2 else (1, 2)
            state = tuple(ring[(i-passes) % 3] for i in range(3))
            return (a, b, 0, 0, 0, 0, 5+ticks, 0, *state, 0, 0, 1, 0, n+1-fuel, 1, 0, 7+fuel)

        pairs, rest = divmod(n+1, 3)
        fuel_date = 2*pairs+rest if alternates else n+1
        date = 3 if alternates else 2
        name = 'alternating_ordered_mixed_bodies' if alternates else 'fixed_ordered_mixed_bodies'
        yield name, ordered(alternates), entry, (
            Query(date-1, 8), Query(n+17, 8, date=date), Query(n+17, 8, output(date), date),
            Query(fuel_date-1, 15), Query(n+17, 15, date=fuel_date),
            Query(n+17, 15, output(fuel_date), fuel_date), Query(n+17, None, output(n+17)),
        )

    left = (move(8, 11), move(9, 8), move(11, 9), copy(14, 15, 16), move(15, 14))
    right = (move(8, 12), move(10, 8), move(12, 10), move(16, 17), move(17, 16))
    head = (copy(0, 2, 3), move(3, 0), Call(move(2, 4), left))
    quantum = 2*n+1
    entry = (quantum, 0, 0, 0, 0, 0, 5, 0, *ring, 0, 0, 0, 2, 0, 7, 0)

    def d0_output(t):
        state = tuple(ring[(i-t) % 3] for i in range(3))
        return (quantum, 0, 0, 0, 0, 0, 5+quantum*t, 0, *state, 0, 0, 0, 2, 0, 7+2*quantum*t, 0)

    linked = (*head, move(4, 5), Call(move(5, 6), right))
    yield 'noncommuting_d0_with_large_child_payments', linked, entry, (
        Query(1, 8), Query(n, 8, date=2), Query(n, 8, d0_output(2), 2), Query(n, None, d0_output(n)),
    )
    alternating = (*head, copy(4, 5, 7), Call(move(5, 6), right), Call(move(7, 18), left))
    state = (1, 1, 0) if n % 2 else ring
    out = (quantum, 0, 0, 0, 0, 0, 5+quantum*n, 0, *state, 0, 0, 0, 2, 0, 7+4*quantum*n, 0, 9+quantum*n)
    yield 'identical_bodies_separated_by_noncommuting_sibling', alternating, (*entry, 9), (
        Query(n, 8), Query(n, 8, out), Query(n, None, out),
    )
    growth = (copy(0, 19, 20), move(20, 0), copy(19, 21, 22), move(21, 19), move(22, 23), move(23, 22))
    out = (*d0_output(n), 0, quantum*n, 0, 0, quantum*n*(n+1)//2, 0)
    yield 'ordered_quota_ignores_unrelated_quadratic_controller_state', (*linked, *growth), (*entry, 0, 0, 0, 0, 0, 0), (
        Query(n, None, out), Query(n, 8, date=2),
    )

    # A nested rotary can reach zero at an inner boundary and restore it
    # before a parent sample. The emitted total grows even while the core repeats.
    entry = (2, 0, 0, 2, 0, 1, 0, 0, 1, 0, 1, 0, 0, 0, 7)
    out = (2+2*n, *entry[1:14], 7+n*(n+1))
    yield 'nested_samples_skip_every_inner_zero', nested_rotary(), entry, (
        Query(n, 8), Query(n, 8, out), Query(n, None, out),
    )
    entry = (*entry[:3], 1, *entry[4:])
    out = (4, 0, 0, 1, 0, 1, 0, 0, 0, 1, 1, 0, 0, 0, 12)
    yield 'nested_first_sample_skips_second_hits', nested_rotary(), entry, (
        Query(1, 8), Query(n, 8, date=2), Query(n, 8, out, 2),
    )

    load = (((5, 6), (), (7, 8)), Call(move(7, 10), (((11, 12), (), (13, 14)), move(13, 12))),
            move(8, 9), move(9, 6))
    ticks = 2*n+n*(n-1)//2
    amount = 3*(ticks-(n+1))+1
    stock = 2*amount+100
    entry = (2, 0, 0, 1, 0, stock, 3, 0, 0, 0, 7, amount, 1, 0, 13)
    out = (2+n, 0, 0, 1, 0, stock-3*ticks, 3, 0, 0, 0, 7+3*ticks, 0, 1, 0, 13+amount)
    yield 'nested_absorbing_zero_under_quadratic_clock', outer(load), entry, (
        Query(n-1, 11), Query(n+17, 11, date=n), Query(n+17, 11, out, n),
    )


def run_large_python(index):
    _, raw, entry, queries = tuple(cases((1 << 88)+17))[index]
    pid, _, values, names = fixture(raw, entry)
    plan = Pool().analyze(pid)
    return [python_query(plan, values, q.horizon, None if q.stop is None else names.index(q.stop),
                         q.values is not None) for q in queries]


class ComposedClockTests(unittest.TestCase):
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
        for index, (name, raw, entry, queries) in enumerate(cases((1 << 88)+17)):
            pid, _, values, names = fixture(raw, entry)
            with self.subTest(case=name):
                if native:
                    answers = large_native(pid, values, names, queries)
                else:
                    command = (sys.executable, '-B', '-c',
                               'import json,sys; from test_hierarchy_composition import run_large_python; '
                               'print(json.dumps(run_large_python(int(sys.argv[1]))))', str(index))
                    result = subprocess.run(command, cwd=HERE, check=True, capture_output=True, text=True, timeout=15)
                    answers = json.loads(result.stdout)
                for answer, query in zip(answers, queries, strict=True):
                    self.assert_query(answer, query, names)

    def test_python_large(self):
        self.compare_large(False)

    def test_native_large(self):
        self.compare_large(True)

    def compare_literal(self, native=None):
        rng, pool = Random(24619), Pool()
        programs = [(raw, tuple(min(5, v) for v in entry)) for _, raw, entry, _ in cases(31)]
        # The first child changes the second guard. This needs the exact fallback.
        feedback = (Call(move(0, 1), (move(4, 5), move(6, 4))),
                    Call(((1,), (5,), (2,)), (move(7, 8),)), move(2, 3), move(3, 0))
        programs.append((feedback, (4, 0, 0, 0, 1, 0, 0, 4, 0)))
        for raw, entry in programs:
            pid, tree, _, names = fixture(raw, entry)
            plan = pool.analyze(pid)
            ident = None if native is None else native.request(f'analyze {pid}')['id']
            for initial in (entry, *(tuple(rng.randrange(4) for _ in entry) for _ in range(3))):
                values = tuple(initial[v] for v in names)
                state, eventual = values, set()
                for _ in range(40):
                    eventual.update(v for v, value in enumerate(state) if not value)
                    state = literal_hierarchy(tree, state, 1)[0]
                for horizon in (0, 1, 3, 17, 33, 67):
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

    def test_limited_numbering_and_sqlite(self):
        _, raw, entry, _ = tuple(cases(31))[3]
        pid, tree, values, names = fixture(raw, entry)
        limits = Limits(1, None, None, 2)
        constrained, local_names = encode(raw, limits=limits, index_to_name=True)
        self.assertEqual((translate(constrained, source=limits), local_names), (pid, names))
        horizon, stop = 113, names.index(15)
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
