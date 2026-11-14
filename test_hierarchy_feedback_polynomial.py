"""Higher-degree payments are observed at complete parent passes."""

from dataclasses import dataclass
import json
from math import comb
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Callable
import unittest

from d0 import Pool
from pid import Call, Limits, encode, translate
from test_d0_sqlite import BUILD, HERE, Native
from test_hierarchy import fixture, literal_hierarchy, native_query
from test_hierarchy_clocks import Query, large_native, move, python_query


def add(source, target, scratch, guards=()):
    return ((source,), guards, (target, scratch)), move(scratch, source)


def clock_slots(degree):
    return 0, 9, *range(11, degree+9)


def update_clock(slots, scratch=10):
    return tuple(row for target, source in zip(slots, slots[1:]) for row in add(source, target, scratch))


def payments(coefficients, elapsed):
    return sum(amount*comb(elapsed, order) for order, amount in enumerate(coefficients, 1))


def clock_values(coefficients, elapsed):
    return tuple(sum(amount*comb(elapsed, order) for order, amount in enumerate(coefficients[start:]))
                 for start in range(len(coefficients)))


@dataclass(frozen=True)
class Example:
    tree: tuple
    entry: tuple
    stop: int
    date: int | None
    state: Callable[[int], tuple]


def projected(degree, hit, quota=3, unit=1, *, guarded=False, early=False, delayed=False):
    slots = clock_slots(degree)
    coefficients = (0, 0, *(1,)*(degree-2)) if delayed else (quota, *(1,)*(degree-1))
    gate = max(10, slots[-1])+1
    body = (*add(2, 4, 3, (gate,) if guarded else ()), ((5, 6), (), (7, 8)), move(7, 6))
    raw = (Call(((0,), (5,) if guarded else (), (1,)), body), move(4, 0), *update_clock(slots))
    stock = (unit*payments(coefficients, hit-1)+1 if early else unit*payments(coefficients, hit)-1)
    entry = [0]*(gate+int(guarded))
    entry[1], entry[2], entry[5], entry[6], entry[8] = 5, 1, stock, unit, 11
    for variable, value in zip(slots, coefficients, strict=True):
        entry[variable] = value
    if guarded:
        entry[gate] = 1

    def state(elapsed):
        ticks = payments(coefficients, elapsed)
        spent = min(stock, unit*ticks)
        paid = min(ticks, (stock+unit-1)//unit) if guarded else ticks
        output = entry.copy()
        output[1], output[5], output[8] = 5+paid, stock-spent, 11+spent
        for variable, value in zip(slots, clock_values(coefficients, elapsed), strict=True):
            output[variable] = value
        return tuple(output)

    return Example(raw, tuple(entry), 5, hit, state)


def rotary(quota=3, never=False):
    coefficients = (2+2*quota, 2, 2) if never else (quota, 1, 1)
    slots = clock_slots(3)
    period = 2 if never else 6
    ring = tuple(range(12, 12+period))
    scratch = ring[-1]+1
    hole = 1 if never else 2
    initial = tuple(0 if i == hole else 2+i for i in range(period))
    turns = (move(ring[0], scratch), *(move(b, a) for a, b in zip(ring, ring[1:])), move(scratch, ring[-1]))
    raw = (Call(move(0, 1), (*add(2, 4, 3), *turns)), move(4, 0), *update_clock(slots))
    entry = [0]*(scratch+1)
    entry[1], entry[2] = 5, 1
    for variable, value in zip(slots, coefficients, strict=True):
        entry[variable] = value
    for variable, value in zip(ring, initial, strict=True):
        entry[variable] = value

    def state(elapsed):
        ticks = payments(coefficients, elapsed)
        output = entry.copy()
        output[1] += ticks
        for variable, value in zip(slots, clock_values(coefficients, elapsed), strict=True):
            output[variable] = value
        for i, variable in enumerate(ring):
            output[variable] = initial[(i+ticks)%period]
        return tuple(output)

    return Example(raw, tuple(entry), ring[0], None if never else 16, state)


def coupled(hit, quota=3, *, unit=1, after=False, degree=3):
    slots = clock_slots(degree)
    coefficients = (quota, *(1,)*(degree-1))
    ticks = payments(coefficients, hit)
    stock = unit*ticks-1
    full_timer = clock_values(coefficients, hit)[0]
    debit = (((5, 6), (), (7, 8)), move(7, 6))
    credit = add(2, 4, 3, (5,))
    if unit == 1 and not after:
        body = (((5, 6), (), (7, 4)), move(7, 6))
        returned = (((4,), (), (0, 8)),)
    else:
        body = (*debit, *credit) if after else (*credit, *debit)
        returned = (move(4, 0),)
    raw = (Call(move(0, 1), body), *returned, *update_clock(slots))
    entry = [0]*(slots[-1]+1)
    entry[1], entry[2], entry[5], entry[6], entry[8] = 5, 1, stock, unit, 11
    for variable, value in zip(slots, coefficients, strict=True):
        entry[variable] = value
    # At the final minimum, a unit-1 debit returns one tick less. A unit-3
    # payment guarded after the debit also misses its last credit.
    cut_timer = full_timer-int(unit == 1 or after)

    def state(elapsed):
        output = entry.copy()
        for variable, value in zip(slots, clock_values(coefficients, elapsed), strict=True):
            output[variable] = value
        paid = payments(coefficients, elapsed)
        if elapsed == hit:
            output[0] = cut_timer
        elif elapsed > hit:
            output[0] = clock_values(coefficients[1:], elapsed-1)[0]
            paid = ticks+cut_timer+payments(coefficients[1:], elapsed-1)-payments(coefficients[1:], hit)
        spent = min(stock, unit*paid)
        output[1], output[5], output[8] = 5+paid, stock-spent, 11+spent
        return tuple(output)

    return Example(raw, tuple(entry), 5, hit, state)


def siblings(hit, quota=3):
    coefficients = (quota, 1, 1)
    stock = payments(coefficients, hit)-1
    first = Call(move(0, 1), (*add(2, 3, 10), ((6, 7), (), (8, 9)), move(8, 7)))
    second = Call(move(3, 4), add(5, 0, 11))
    raw = (first, second, *add(12, 0, 13), *add(14, 12, 13))
    entry = (quota, 5, 1, 0, 7, 1, stock, 1, 0, 11, 0, 0, 1, 0, 1)

    def state(elapsed):
        ticks = payments(coefficients, elapsed)
        timer, increment, _ = clock_values(coefficients, elapsed)
        spent = min(stock, ticks)
        return timer, 5+ticks, 1, 0, 7+ticks, 1, stock-spent, 1, 0, 11+spent, 0, 0, increment, 0, 1

    return Example(raw, entry, 6, hit, state)


def nested(hit, quota=3):
    outer = (quota, 1)
    child = projected(3, payments(outer, hit-1)+1)
    timer, counter, ramp, scratch, constant = range(len(child.entry), len(child.entry)+5)
    raw = (*add(ramp, timer, scratch), Call(move(timer, counter), child.tree), *add(constant, ramp, scratch))

    def state(elapsed):
        paid = payments(outer, elapsed)
        return (*child.state(paid), 0, 7+paid, quota+elapsed, 0, 1)

    return Example(raw, (*child.entry, 0, 7, quota, 0, 1), child.stop, hit, state)


def signed_crossing(a, *, equality=False):
    b = a if equality else 2*a
    quota, falling = a*b-2*(a+b)+2, 2*(a+b)-8
    coefficients = (quota, 0, 6)
    slots = clock_slots(3)
    compare = (*add(1, 16, 17), *add(12, 18, 19), ((16, 18), (), ()))
    watch = (((14,), (16,), (15,)), ((14,), (), ()), move(15, 14)) if equality else (((14,), (18,), ()),)
    raw = (Call(move(0, 1), add(2, 4, 3)), move(4, 0), *update_clock(slots),
           *add(13, 12, 17), *add(20, 13, 19), *compare, *watch, ((16,), (), ()), ((18,), (), ()))
    entry = [0]*21
    entry[0], entry[1], entry[2], entry[11], entry[14], entry[20] = quota, a*b, 1, 6, 1, falling
    date = a+int(not equality)

    def state(elapsed):
        output = entry.copy()
        for variable, value in zip(slots, clock_values(coefficients, elapsed), strict=True):
            output[variable] = value
        output[1] += payments(coefficients, elapsed)
        output[12], output[13], output[14] = falling*comb(elapsed, 2), falling*elapsed, int(elapsed < date)
        return tuple(output)

    return Example(raw, tuple(entry), 14, date, state)


def cases(hit):
    for degree in range(3, 7):
        yield f'projected_degree_{degree}', projected(degree, hit, unit=3 if degree%2 == 0 else 1)
    yield 'initially_idle_cubic_clock', projected(3, hit, delayed=True)
    yield 'guarded_cubic_partial_debit', projected(3, hit, unit=3, guarded=True, early=True)
    yield 'restorative_first_root_zero_at_16', rotary()
    yield 'restorative_zero_never_sampled', rotary(never=True)
    yield 'coupled_cubic_returns_actual_delta', coupled(hit)
    yield 'coupled_cubic_guard_after_partial_delta', coupled(hit, unit=3, after=True)
    yield 'coupled_quartic_returns_actual_delta', coupled(hit, degree=4)
    for degree in (5, 6):
        yield f'coupled_degree_{degree}_returns_actual_delta', coupled(hit, degree=degree)
    yield 'cubic_credit_passes_through_sibling', siblings(hit)
    yield 'quadratic_parent_samples_cubic_child', nested(hit)
    yield 'signed_cubic_interior_dip', signed_crossing(max(5, hit//3))
    yield 'signed_cubic_equality_only', signed_crossing(max(5, hit//3), equality=True)


def queries(example, horizon):
    date, stop = example.date, example.stop
    if date is not None:
        yield Query(date-1, stop)
        yield Query(date-1, stop, example.state(date-1))
        yield Query(date, stop, date=date)
        yield Query(date+1, stop, date=date)
        yield Query(horizon, stop, example.state(date), date)
    else:
        yield Query(horizon, stop)
        yield Query(horizon, stop, example.state(horizon))
    yield Query(horizon, None, example.state(horizon))


def large_python(index):
    horizon = (1 << 96)+3
    _, example = tuple(cases(horizon-3))[index]
    pid, _, entry, names = fixture(example.tree, example.entry)
    plan = Pool().analyze(pid)
    return [python_query(plan, entry, q.horizon, None if q.stop is None else names.index(q.stop),
                         q.values is not None) for q in queries(example, horizon)]


class FeedbackPolynomialTests(unittest.TestCase):
    def compare_query(self, answer, query, names, known_date):
        if query.values is not None:
            self.assertEqual(tuple(answer['values']), tuple(query.values[v] for v in names))
            if query.stop is not None:
                self.assertEqual((answer['steps'], answer['first_zero'], answer['terminated']),
                                 (query.horizon if query.date is None else query.date,
                                  query.date, query.date is not None))
        elif query.date is not None:
            self.assertEqual((answer['status'], answer['steps']), ('FOUND', query.date))
        elif known_date is not None or answer['status'] != 'NEVER':
            self.assertEqual((answer['status'], answer['steps']), ('UP_TO', query.horizon))

    def compare_large(self, native):
        horizon = (1 << 96)+3
        for index, (name, example) in enumerate(cases(horizon-3)):
            with self.subTest(case=name):
                pid, _, entry, names = fixture(example.tree, example.entry)
                checks = tuple(queries(example, horizon))
                if native:
                    answers = large_native(pid, entry, names, checks)
                else:
                    command = (sys.executable, '-B', '-c',
                               'import json,sys; from test_hierarchy_feedback_polynomial import large_python; '
                               'print(json.dumps(large_python(int(sys.argv[1]))))', str(index))
                    result = subprocess.run(command, cwd=HERE, check=True, capture_output=True, text=True, timeout=15)
                    answers = json.loads(result.stdout)
                for answer, query in zip(answers, checks, strict=True):
                    self.compare_query(answer, query, names, example.date)

    def test_python_large(self):
        self.compare_large(False)

    def test_native_large(self):
        self.compare_large(True)

    def compare_literal(self, native=None):
        pool = Pool()
        for name, example in cases(7):
            pid, tree, entry, names = fixture(example.tree, example.entry)
            plan = pool.analyze(pid)
            ident = None if native is None else native.request(f'analyze {pid}')['id']
            stop = names.index(example.stop)
            for horizon in (0, 1, 5, 7, 9, 17) if name.startswith('restorative') else (0, 1, 5, 7, 10):
                with self.subTest(case=name, horizon=horizon):
                    state, steps, date, stopped = literal_hierarchy(tree, entry, horizon, stop)
                    self.assertEqual(state, tuple(example.state(steps)[v] for v in names))
                    self.assertEqual(date, example.date if example.date is not None and example.date <= horizon else None)
                    if native is None:
                        observed = python_query(plan, entry, horizon, stop, True)
                        answer = python_query(plan, entry, horizon, stop, False)
                    else:
                        observed = native_query(native, 'evaluatel0', ident, entry, horizon, stop)
                        answer = native_query(native, 'firstzerountil', ident, entry, horizon, stop)
                    self.assertEqual((tuple(observed['values']), observed['steps'], observed['first_zero'],
                                      observed['terminated']), (state, steps, date, stopped))
                    self.compare_query(answer, Query(horizon, example.stop, date=date), names, example.date)

    def test_python_literal(self):
        self.compare_literal()

    def test_native_literal(self):
        with Native() as native:
            self.compare_literal(native)

    def test_sqlite_and_limited_numbering(self):
        example = projected(3, 79, unit=3, guarded=True, early=True)
        pid, _, entry, names = fixture(example.tree, example.entry)
        limits = Limits(1, None, None, 1)
        constrained, local_names = encode(example.tree, limits=limits, index_to_name=True)
        self.assertEqual((translate(constrained, source=limits), local_names), (pid, names))
        stop = names.index(example.stop)
        pool = Pool()
        plan = pool.analyze(constrained, limits=limits)
        expected = tuple(example.state(79)[v] for v in names), 79, 79, True
        answer = plan.evaluate(entry, 82, stop_variable=stop)
        self.assertEqual((answer.values, answer.steps, answer.first_zero, answer.terminated), expected)
        with Native() as native, tempfile.TemporaryDirectory(dir=BUILD) as folder:
            source = Path(folder)/'python.sqlite3'
            saved = Path(folder)/'gmp.sqlite3'
            pool.save(source)
            native.request('load '+json.dumps(source.as_posix()))
            ident = native.request(f'analyze {constrained} 1 - - 1')['id']
            got = native_query(native, 'evaluatel0', ident, entry, 82, stop)
            self.assertEqual((tuple(got['values']), got['steps'], got['first_zero'], got['terminated']), expected)
            native.request('save '+json.dumps(saved.as_posix()))
            loaded = Pool().load(saved).analyze(constrained, limits=limits)
            self.assertEqual(loaded.evaluate(entry, 82, stop_variable=stop), answer)


if __name__ == '__main__':
    unittest.main()
