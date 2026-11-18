"""Root STOP dates with large child values outside the observation."""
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


def move(source, target):
    return (source,), (), (target,)


def growth(source, first, second):
    return ((source,), (), (first, second)), move(first, source), move(second, source)


def cases(timer):
    # The count feeds a delta after the call. The child's exponential output
    # shares the root group but cannot affect that delta.
    yield ((Call(move(0, 1), growth(2, 3, 4)), ((1, 5), (), (0,))),
           (timer, 1, 1, 0, 0, timer+1), 1, 1)

    # The outer guard cuts the call short, and the inner return count feeds
    # a delta one level below the root. Each STOP needs a different slice.
    nested = (Call(((0,), (8,), (1,)),
                   (Call(move(2, 3), growth(4, 5, 6)), ((3, 7), (), ()), move(8, 9))),)
    nested_values = (2, 0, timer, 1, 1, 0, 0, timer+1, 1, 0)
    yield nested, nested_values, 7, 1
    yield nested, nested_values, 0, None

    # Child-internal zeros only count at the return to the root.
    swap = (move(2, 4), move(3, 2), move(4, 3))
    yield ((Call(move(0, 1), swap+growth(5, 6, 7)),),
           (timer, 0, 1, 0, 0, 1, 0, 0), 2, 1 if timer & 1 else None)

    # A numeric component determines the endpoint while a different one grows.
    debit = (((2, 3), (), (4,)), move(4, 3))
    yield ((Call(move(0, 1), debit+growth(5, 6, 7)),),
           (timer, 0, timer+1, 1, 0, 1, 0, 0), 2, None)
    yield ((Call(move(0, 1), debit+growth(5, 6, 7)),),
           (timer, 0, timer, 1, 0, 1, 0, 0), 2, 1)

    # The dead branch shares the numeric component through a delta output.
    coupled = (((2, 3), (), (4, 5)), move(4, 3), *growth(5, 6, 7))
    yield ((Call(move(0, 1), coupled),), (timer, 0, timer, 1, 0, 1, 0, 0), 2, 1)


class HierarchyProjectionTests(unittest.TestCase):
    def compare_dates(self, query):
        for timer in (4, 5, 1 << 128, (1 << 128)+1):
            for raw, original, observed, expected in cases(timer):
                pid, body, values, names = fixture(raw, original)
                stop = names.index(observed)
                with self.subTest(pid=pid, timer=timer, stop=stop):
                    if timer < 6:
                        self.assertEqual(literal_hierarchy(body, values, 1, stop)[2], expected)
                    actual = query(pid, values, 1, stop)
                    if expected is None:
                        self.assertIn(actual[0], ('NEVER', 'UP_TO'))
                    else:
                        self.assertEqual(actual, ('FOUND', expected))

    def test_python_date_ignores_growth(self):
        pool = Pool()

        def query(pid, values, steps, stop):
            date = pool.analyze(pid).first_zero_until(values, steps, stop)
            return date.status, date.steps

        self.compare_dates(query)

    def test_gmp_date_ignores_growth(self):
        with Native() as native:
            def query(pid, values, steps, stop):
                plan = native.request(f'analyze {pid}')
                date = native_query(native, 'firstzerountil', plan['id'], values, steps, stop)
                return date['status'], date['steps']

            self.compare_dates(query)

    def test_isolated_guard_certifies_timer_stays_positive(self):
        raw = (Call(((0,), (1,), (2,)), (move(1, 3),)),)
        pid, _, values, names = fixture(raw, (5, 7, 2, 0))
        stop = names.index(0)
        result = Pool().analyze(pid).first_zero_until(values, 64, stop)
        self.assertEqual(result.status, 'NEVER')
        with Native() as native:
            plan = native.request(f'analyze {pid}')
            result = native_query(native, 'firstzerountil', plan['id'], values, 64, stop)
            self.assertEqual(result['status'], 'NEVER')


if __name__ == '__main__':
    unittest.main()
