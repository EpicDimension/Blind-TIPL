"""Activation at an original CALL position and STOP at complete passes."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import unittest

from d0 import Pool
from pid import Call
from test_d0_sqlite import Native
from test_hierarchy import fixture, literal_hierarchy, native_query
from test_hierarchy_clocks import Query, large_native, python_query, run_large_python_batch


def move(source, target):
    return (source,), (), (target,)


FUEL = (((4,), (), (5, 6)), move(6, 4), ((5, 7), (), ()), move(5, 1))
CHILD = Call(((0,), (1,), ()), (move(2, 3),))
CALL_BEFORE = (CHILD, *FUEL)
CALL_AFTER = (*FUEL, CHILD)
RESTORED = (*FUEL, ((3,), (1,), ()), CHILD)
NESTED = (Call(((8,), (7,), (9,)), CALL_BEFORE),)


def rotor(start, length):
    end = start+length
    return (move(start, end), *(move(v+1, v) for v in range(start, end-1)), move(end, end-1))


def periodic(left, right, *, between=False, missing=False):
    other = left+3
    rows1, rows2 = rotor(2, left), rotor(other, right)
    call = Call(((2,), (other,), ()), (move(0, 1),))
    raw = (*rows1, call, *rows2) if between else (*rows1, *rows2, call)
    values = [0]*(other+right+1)
    values[0] = values[2+left-1] = 1
    values[other+right-1-int(missing)] = 1
    return raw, tuple(values)


def large_cases():
    fuel = 1 << 128
    values = (1, 0, 5, 5, 1, 0, 0, fuel)
    yield CALL_BEFORE, values, (
        Query(fuel+3, 2, (0, 2, 0, 10, 1, 0, 0, 0), fuel+2),
        Query(fuel+3, 2, date=fuel+2),
        Query(fuel+3, 7, (1, 0, 5, 5, 1, 0, 0, 0), fuel),
        Query(fuel+3, 7, date=fuel),
    )
    yield CALL_AFTER, values, (
        Query(fuel+3, 2, (0, 1, 0, 10, 1, 0, 0, 0), fuel+1),
        Query(fuel+3, 2, date=fuel+1),
    )
    yield RESTORED, values, (
        Query(fuel+1, 3, (0, 1, 0, 5, 1, 0, 0, 0)),
        Query(fuel+1, 3),
        Query(fuel+3, 3, (0, 2, 0, 0, 1, 0, 0, 0), fuel+2),
        Query(fuel+3, 3, date=fuel+2),
    )
    yield NESTED, values+(fuel+5, 3), (
        Query(1, 7, (1, 0, 5, 5, 1, 0, 0, 0, 5, fuel+3), 1),
        Query(1, 7, date=1),
    )
    raw, values = periodic(6, 6, missing=True)
    yield raw, values, (Query(6*fuel, 0, values), Query(6*fuel, 0))

    # Every real call recharges the fuel, so the period contains a wait.
    # The observer grows once per cycle and must be reconstructed exactly.
    payload = (((1,), (), ()), ((8,), (), (7, 9)), move(9, 8),
               ((4,), (), (3, 10)), move(10, 4))
    recurrent = (Call(((0,), (1,), (11,)), payload), move(11, 0), *FUEL)
    budget, calls = 11, 1 << 100
    values = (1, 0, 0, 0, 1, 0, 0, budget, budget, 0, 0, 0)
    output = (1, 0, 0, calls, 1, 0, 0, budget-1, budget, 0, 0, 0)
    horizon = (budget+1)*calls+1
    yield recurrent, values, (Query(horizon, 4, output), Query(horizon, 4))


def run_large_python(index):
    raw, entry, queries = tuple(large_cases())[index]
    pid, _, values, names = fixture(raw, entry)
    plan = Pool().analyze(pid)
    return [python_query(plan, values, q.horizon, names.index(q.stop), q.values is not None) for q in queries]


class HierarchyWaitTests(unittest.TestCase):
    def assert_date(self, status, steps, expected, horizon):
        if expected is not None:
            self.assertEqual((status, steps), ('FOUND', expected))
        else:
            self.assertIn(status, ('UP_TO', 'NEVER'))
            if status == 'UP_TO':
                self.assertEqual(steps, horizon)

    def compare_literal(self, native=None):
        pool = Pool()
        for raw, entry, stop, date in (
            (*periodic(9, 11), 0, 98),
            (*periodic(9, 11, between=True), 0, 44),
            (*periodic(6, 6, missing=True), 0, None),
            (CALL_BEFORE, (1, 0, 5, 5, 1, 0, 0, 98), 2, 100),
            (CALL_AFTER, (1, 0, 5, 5, 1, 0, 0, 98), 2, 99),
            (RESTORED, (1, 0, 5, 5, 1, 0, 0, 98), 3, 100),
        ):
            pid, tree, values, names = fixture(raw, entry)
            stop = names.index(stop)
            plan = pool.analyze(pid)
            identifier = None if native is None else native.request(f'analyze {pid}')['id']
            self.assertEqual(literal_hierarchy(tree, values, 130, stop)[2], date)
            for horizon in (0, 1, 65, 97, 98, 99, 100, 130, 300):
                expected = literal_hierarchy(tree, values, horizon, stop)
                with self.subTest(pid=pid, horizon=horizon):
                    if native is None:
                        evaluated = python_query(plan, values, horizon, stop, True)
                        bounded = python_query(plan, values, horizon, stop, False)
                    else:
                        evaluated = native_query(native, 'evaluatel0', identifier, values, horizon, stop)
                        bounded = native_query(native, 'firstzerountil', identifier, values, horizon, stop)
                    self.assertEqual((tuple(evaluated['values']), evaluated['steps'], evaluated['first_zero'],
                                      evaluated['terminated']), expected)
                    self.assert_date(bounded['status'], bounded['steps'], expected[2], horizon)

    def compare_large(self, native=False):
        fixtures = tuple(large_cases())
        python_result = (None if native else
                         run_large_python_batch('test_hierarchy_wait', 'run_large_python', len(fixtures)))
        for index, (raw, entry, queries) in enumerate(fixtures):
            pid, _, values, names = fixture(raw, entry)
            with self.subTest(pid=pid):
                if native:
                    answers = large_native(pid, values, names, queries, test=self)
                else:
                    answers = python_result(index)
                for answer, query in zip(answers, queries, strict=True):
                    if query.values is None:
                        self.assert_date(answer['status'], answer['steps'], query.date, query.horizon)
                    else:
                        self.assertEqual(tuple(answer['values']), tuple(query.values[v] for v in names))
                        self.assertEqual((answer['steps'], answer['first_zero'], answer['terminated']),
                                         (query.horizon if query.date is None else query.date,
                                          query.date, query.date is not None))

    def test_python_wait_matches_literal(self):
        self.compare_literal()

    def test_native_wait_matches_literal(self):
        with Native() as native:
            self.compare_literal(native)

    def test_python_large_wait(self):
        self.compare_large()

    def test_native_large_wait(self):
        self.compare_large(native=True)


if __name__ == '__main__':
    unittest.main()
