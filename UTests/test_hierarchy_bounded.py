"""A short child body still spends the exact number of passes at its CALL."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import json
from pathlib import Path
from random import Random
import tempfile
import unittest

from d0 import Pool
from pid import Call, Limits, encode, translate
from test_d0_sqlite import BUILD, Native
from test_hierarchy import fixture, literal_hierarchy, literal_hierarchy_queries, native_query
from test_hierarchy_clocks import Query, large_native, python_query, run_large_python_batch


def move(source, target):
    return (source,), (), (target,)


def copy(source, first, second):
    return (source,), (), (first, second)


GATED = (Call(((0,), (1,), (2,)), (((3,), (4, 5), (6, 7)),)),
         move(6, 3), move(7, 8), move(8, 7), move(2, 9), move(9, 0),
         copy(10, 0, 11), move(11, 10))
GATED_INPUT = (3, 1, 0, 2, 1, 1, 0, 5, 0, 0, 1, 0)
TWO_PASSES = (Call(move(0, 1), (move(4, 5), move(3, 4))),
              move(1, 2), move(2, 0), copy(6, 3, 7), move(7, 6), move(5, 8), move(8, 5))
TWO_INPUT = (3, 0, 0, 1, 0, 5, 1, 0, 0)
FOUR_PASSES = (Call(move(0, 1), (move(6, 7), move(5, 6), move(4, 5), move(3, 4))),
               move(1, 2), move(2, 0), copy(8, 3, 9), move(9, 8), move(7, 10), move(10, 7))
FOUR_INPUT = (4, 0, 0, 1, 0, 0, 0, 5, 1, 0, 0)
QUOTA = (Call(move(0, 1), (copy(2, 3, 4), move(3, 2))), move(1, 0), move(4, 5), move(5, 4))
QUOTA_INPUT = (3, 0, 2, 0, 5, 0)
CUT = (Call(((0,), (2,), (1,)), (((2, 3), (), (4, 5)),)), copy(5, 2, 3),
       ((4, 6), (), (7, 8)), move(8, 6), move(7, 9), move(9, 7))
CUT_INPUT = (11, 0, 1, 1, 0, 0, 1, 3, 0, 0)
SIBLINGS = (CUT[0], copy(5, 2, 3), Call(((1,), (4,), (6,)), (copy(7, 8, 9),)),
            move(8, 7), move(6, 0), ((4,), (), ()), move(9, 10), move(10, 9))
SIBLINGS_INPUT = (4, 0, 1, 1, 0, 0, 0, 2, 0, 5, 0)
NESTED = (Call(move(0, 1), (Call(((2,), (3,), (4,)), (((3, 5), (), (6, 7)),)),)),
          copy(7, 3, 5), move(4, 2), move(1, 8), move(8, 0), move(6, 9), move(9, 6))
NESTED_INPUT = (5, 0, 3, 1, 0, 1, 3, 0, 0, 0)


def small_programs():
    yield GATED, GATED_INPUT
    yield TWO_PASSES, TWO_INPUT
    yield FOUR_PASSES, FOUR_INPUT
    yield QUOTA, QUOTA_INPUT
    yield (*QUOTA, copy(6, 0, 7), move(7, 6)), (*QUOTA_INPUT, 1, 0)
    yield CUT, CUT_INPUT
    yield SIBLINGS, SIBLINGS_INPUT
    yield NESTED, NESTED_INPUT
    # The initial guard and its three suppliers give exactly four passes.
    yield (Call(((0,), (2,), (1,)), (move(2, 6), move(3, 2), move(4, 3), move(5, 4))),
           copy(6, 7, 8), move(7, 6)), (8, 0, 1, 1, 1, 1, 0, 0, 0)
    # The header guard is restored within the body. The ordinary row after
    # it must still execute in the same child pass.
    yield (Call(((0,), (1,), (2,)), (move(1, 3), move(3, 1), move(4, 5))),
           move(2, 6), move(6, 0), move(5, 4)), (3, 1, 0, 0, 2, 0, 0)
    # The first call credits the second call's timer in this root pass.
    yield (Call(((0,), (2,), (1,)), (((2, 3), (), (4, 5)),)), copy(5, 2, 3),
           Call(((1,), (4,), (0,)), (((6,), (4, 7), (8,)),)),
           move(8, 6)), (4, 0, 1, 2, 0, 0, 3, 1, 0)
    # Lower the first call while retaining a sibling whose body keeps growing.
    yield (Call(((0,), (2,), (1,)), (((2, 3), (), (4, 5)),)), copy(5, 2, 3),
           Call(((1,), (4,), (6,)), (copy(7, 8, 9), move(8, 7))),
           move(6, 0), move(9, 10), move(10, 9)), (4, 0, 1, 1, 0, 0, 0, 2, 0, 5, 0)
    # The outer frame has one CALL. The root rearms the interior timer only
    # after the outer frame returns.
    yield (Call(((0,), (2,), (1,)), (Call(((3,), (4,), (5,)),
                                        (((2, 4), (6, 7), (8, 9)),)),)),
           move(1, 0), move(5, 3), copy(9, 2, 4)), (3, 0, 1, 4, 1, 0, 1, 1, 2, 0)


def large_programs():
    horizon = 1 << 72
    yield GATED, GATED_INPUT, (Query(horizon, None,
        (3+horizon, 1, 0, 2, 1, 1, 0, 5+2*horizon, 0, 0, 1, 0)),)
    yield TWO_PASSES, TWO_INPUT, (Query(horizon, None,
        (3, 0, 0, 1, 0, 5+horizon, 1, 0, 0)),)
    yield FOUR_PASSES, FOUR_INPUT, (Query(horizon, None,
        (4, 0, 0, 1, 0, 0, 0, 5+horizon, 1, 0, 0)),)
    yield QUOTA, QUOTA_INPUT, (Query(horizon, None, (3, 0, 2, 0, 5+6*horizon, 0)),)
    yield CUT, (horizon, *CUT_INPUT[1:]), (
        Query(horizon-1, 0),
        Query(horizon+7, 0, date=horizon),
        Query(horizon+7, 0, (0, horizon, 1, 1, 0, 0, 1, 3+horizon, 0, 0), horizon),
        Query(horizon+7, 2, (0, horizon, 1, 1, 0, 0, 1, 3+horizon, 0, 0)),
    )
    yield SIBLINGS, SIBLINGS_INPUT, (Query(horizon, None,
        (4, 0, 1, 1, 0, 0, 0, 2, 0, 5+2*horizon, 0)),)
    yield NESTED, NESTED_INPUT, (Query(horizon, 3,
        (5, 0, 3, 1, 0, 1, 3+horizon, 0, 0, 0)), Query(horizon, 3))
    # The long outer budget is produced at the original CALL position.
    outer = (move(12, 10), Call(move(10, 11), CUT))
    entry = (horizon, *CUT_INPUT[1:], 0, 3, horizon+7)
    output = (0, horizon, 1, 1, 0, 0, 1, 3+horizon, 0, 0, 0, 3+horizon+7, 0)
    yield outer, entry, (Query(1, 0, output, 1), Query(1, 0, date=1))
    outer = (move(12, 10), Call(((10,), (0,), (11,)), CUT))
    output = (*output[:10], 7, 3+horizon, 0)
    yield outer, entry, (Query(1, 0, output, 1), Query(1, 0, date=1))


def run_large_python(index):
    raw, entry, queries = tuple(large_programs())[index]
    pid, _, values, names = fixture(raw, entry)
    plan = Pool().analyze(pid)
    return [python_query(plan, values, q.horizon, None if q.stop is None else names.index(q.stop),
                         q.values is not None) for q in queries]


class BoundedChildTests(unittest.TestCase):
    def assert_date(self, answer, date, horizon):
        if date is not None:
            self.assertEqual((answer['status'], answer['steps']), ('FOUND', date))
        else:
            self.assertIn(answer['status'], ('UP_TO', 'NEVER'))
            if answer['status'] == 'UP_TO':
                self.assertEqual(answer['steps'], horizon)

    def compare_literal(self, native=None):
        pool = Pool()
        random = Random(49104)
        horizons = (0, 1, 4, 9, 64)
        for raw, entry in small_programs():
            for initial in (entry, *(tuple(random.randrange(4) for _ in entry) for _ in range(3))):
                pid, tree, values, names = fixture(raw, initial)
                plan = pool.analyze(pid)
                identifier = None if native is None else native.request(f'analyze {pid}')['id']
                literal_result = literal_hierarchy_queries(tree, values, horizons)
                for horizon in horizons:
                    for stop in (None, *range(len(names))):
                        expected = literal_result(horizon, stop)
                        with self.subTest(pid=pid, horizon=horizon, stop=stop):
                            if native is None:
                                evaluated = python_query(plan, values, horizon, stop, True)
                            else:
                                operation = 'applyl0' if stop is None else 'evaluatel0'
                                evaluated = native_query(native, operation, identifier, values, horizon, stop)
                            self.assertEqual(tuple(evaluated['values']), expected[0])
                            if stop is not None:
                                self.assertEqual((evaluated['steps'], evaluated['first_zero'],
                                                  evaluated['terminated']), expected[1:])
                                date = (python_query(plan, values, horizon, stop, False) if native is None else
                                        native_query(native, 'firstzerountil', identifier, values, horizon, stop))
                                self.assert_date(date, expected[2], horizon)
                                if date['status'] == 'NEVER':
                                    self.assertIsNone(literal_result(horizons[-1], stop)[2])

    def compare_large(self, native=False):
        fixtures = tuple(large_programs())
        python_result = (None if native else
                         run_large_python_batch('test_hierarchy_bounded', 'run_large_python', len(fixtures)))
        for index, (raw, entry, queries) in enumerate(fixtures):
            pid, _, values, names = fixture(raw, entry)
            with self.subTest(pid=pid):
                if native:
                    answers = large_native(pid, values, names, queries, test=self)
                else:
                    answers = python_result(index)
                for answer, q in zip(answers, queries, strict=True):
                    if q.values is None:
                        self.assert_date(answer, q.date, q.horizon)
                    else:
                        self.assertEqual(tuple(answer['values']), tuple(q.values[v] for v in names))
                        if q.stop is not None:
                            self.assertEqual((answer['steps'], answer['first_zero'], answer['terminated']),
                                             (q.horizon if q.date is None else q.date, q.date, q.date is not None))

    def test_python_state_and_stop(self):
        self.compare_literal()

    def test_native_state_and_stop(self):
        with Native() as native:
            self.compare_literal(native)

    def test_python_large(self):
        self.compare_large()

    def test_native_large(self):
        self.compare_large(native=True)

    def test_lowering_keeps_the_limited_pid_numbering(self):
        limits = Limits(1, 0, None, 1)
        limited, limited_names = encode(GATED, limits=limits, index_to_name=True)
        canonical, _, values, names = fixture(GATED, GATED_INPUT)
        self.assertEqual((translate(limited, source=limits), limited_names), (canonical, names))
        horizon = 1024
        expected = (3+horizon, 1, 0, 2, 1, 1, 0, 5+2*horizon, 0, 0, 1, 0)
        expected = tuple(expected[v] for v in names)
        pool = Pool()
        self.assertEqual(pool.analyze(limited, limits=limits).apply(values, horizon), expected)
        with Native() as native:
            identifier = native.request(f'analyze {limited} 1 0 - 1')['id']
            self.assertEqual(tuple(native_query(native, 'applyl0', identifier, values, horizon)['values']), expected)

    def test_warm_sqlite_roundtrip(self):
        raw, entry = CUT, (127, *CUT_INPUT[1:])
        pid, tree, values, names = fixture(raw, entry)
        stop, horizon = names.index(0), 130
        expected = literal_hierarchy(tree, values, horizon, stop)
        pool = Pool()
        plan = pool.analyze(pid)
        child = plan.child(0, 0)
        result = plan.evaluate(values, horizon, stop_variable=stop)
        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated), expected)
        with Native() as native, tempfile.TemporaryDirectory(dir=BUILD) as folder:
            python_db, gmp_db = Path(folder)/'python.sqlite3', Path(folder)/'gmp.sqlite3'
            pool.save(python_db)
            native.request('load '+json.dumps(python_db.as_posix()))
            identifier = native.request(f'analyze {pid}')['id']
            answer = native_query(native, 'evaluatel0', identifier, values, horizon, stop)
            self.assertEqual((tuple(answer['values']), answer['steps'], answer['first_zero'], answer['terminated']),
                             expected)
            self.assertEqual(tuple(native.request(f'child {identifier} 0 0')['map']), child.local_to_global)
            native.request('save '+json.dumps(gmp_db.as_posix()))
            restored = Pool().load(gmp_db).analyze(pid)
            self.assertEqual(restored.child(0, 0).local_to_global, child.local_to_global)
            self.assertEqual(restored.evaluate(values, horizon, stop_variable=stop), result)


if __name__ == '__main__':
    unittest.main()
