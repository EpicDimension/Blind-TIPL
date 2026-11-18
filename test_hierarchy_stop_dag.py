"""Root STOP dates across ordered activations, calls and child returns."""

import unittest

from d0 import Pool
from pid import Call
from test_d0_sqlite import Native
from test_hierarchy import fixture, literal_hierarchy, native_query


def move(source, target):
    return (source,), (), (target,)


def growth(source, a, b):
    return (((source,), (), (a, b)), move(a, source), move(b, source))


def finite_cases():
    # The second child supplies the timer after the first child's turn. The
    # first child empties the observer on the next pass.
    delayed = (Call(((0,), (), ()), (move(1, 2),)),
               Call(((3,), (), ()), (move(4, 0),)))
    yield delayed, (0, 11, 0, 5, 3), 1, 2

    # STOP samples the root boundary, after the second child restores the guard.
    restored = (Call(((0,), (1,), ()), (move(1, 2),)),
                Call(((3,), (), ()), (move(2, 1),)))
    yield restored, (1, 2, 0, 3), 1, None

    # An inner count pays an outer source. All calls are still one root atom.
    nested = (Call(((0,), (), ()), (move(1, 2),)),
              Call(((3,), (), ()), (Call(move(4, 0), (move(5, 6),)),)))
    yield nested, (0, 11, 0, 5, 3, 2, 0), 1, 2

    # A delta may empty either source, with a later sibling restoring one.
    debit = (Call(((0,), (), ()), (((1, 2), (), (3,)),)),
             Call(((4,), (), ()), (move(3, 1),)))
    yield debit, (5, 7, 3, 0, 2), 2, 1


class HierarchyStopDAGTests(unittest.TestCase):
    def check_saturated_dates(self, query):
        first = Call(move(0, 1), growth(2, 3, 4))
        for extra in range(1, 68):
            payload = growth(6, 7, 8) + (move(8, 6),)*extra
            raw = (first, Call(move(2, 5), payload), move(5, 9))
            pid, _, values, names = fixture(raw, (3, 0, 1, 0, 0, 0, 1, 0, 0, 0))
            self.assertEqual(query(pid, values, 128, names.index(2)), ('FOUND', 1))

        pid = 1633003711143709914739201
        values = (64, 0, 1, 0, 0, 0, 1, 0, 0, 0)
        for horizon in (64, 128, 1 << 96):
            self.assertEqual(query(pid, values, horizon, 2), ('FOUND', 1))

        nested = 10279734969952476039292748565
        values = (1, 0, 64, 0, 1, 0, 0, 0, 1, 0, 0, 0)
        self.assertEqual(query(nested, values, 1 << 96, 4), ('FOUND', 1))

    def check_dates(self, query):
        for raw, original, variable, wanted in finite_cases():
            pid, tree, values, names = fixture(raw, original)
            stop = names.index(variable)
            self.assertEqual(literal_hierarchy(tree, values, 8, stop)[2], wanted)
            for t in (0, 1, 2, 8, 128, (1 << 96)-1, (1 << 96)+1):
                with self.subTest(pid=pid, t=t, stop=stop):
                    status, date = query(pid, values, t, stop)
                    if wanted is not None and wanted <= t:
                        self.assertEqual((status, date), ('FOUND', wanted))
                    elif wanted is not None:
                        self.assertEqual((status, date), ('UP_TO', t))
                    elif t >= 8:
                        self.assertEqual(status, 'NEVER')
                    else:
                        self.assertIn(status, ('UP_TO', 'NEVER'))

        # The second child would require 2^64 output bits. The STOP slice can
        # compute its timer without evaluating its exponential payload.
        raw = (Call(move(0, 1), growth(2, 3, 4)),
               Call(move(2, 5), growth(6, 7, 8)), move(5, 9))
        pid, _, values, names = fixture(raw, (64, 0, 1, 0, 0, 0, 1, 0, 0, 0))
        self.assertEqual(query(pid, values, 1 << 96, names.index(2)), ('FOUND', 1))

        # A projected clock inside another call still needs its own quota.
        nested = 10279734969952476039292748565
        nested_input = (1, 0, 64, 0, 1, 0, 0, 0, 1, 0, 0, 0)
        self.assertEqual(query(nested, nested_input, (1 << 96)+1, 4), ('FOUND', 1))

    def test_python_dates(self):
        pool = Pool()

        def query(pid, values, horizon, stop):
            answer = pool.analyze(pid).first_zero_until(values, horizon, stop)
            return answer.status, answer.steps

        self.check_dates(query)

    def test_python_large_date_after_projection_capacity(self):
        pool = Pool()

        def query(pid, values, horizon, stop):
            date = pool.analyze(pid).first_zero_until(values, horizon, stop)
            return date.status, date.steps

        self.check_saturated_dates(query)
        self.assertEqual(len(pool._hierarchy_date_slices[0]), 64)

    def test_gmp_large_date_after_projection_capacity(self):
        with Native() as native:
            def query(pid, values, horizon, stop):
                identifier = native.request(f'analyze {pid}')['id']
                date = native_query(native, 'firstzerountil', identifier, values, horizon, stop)
                return date['status'], date['steps']

            self.check_saturated_dates(query)

    def test_gmp_dates(self):
        with Native() as native:
            def query(pid, values, horizon, stop):
                identifier = native.request(f'analyze {pid}')['id']
                answer = native_query(native, 'firstzerountil', identifier, values, horizon, stop)
                return answer['status'], answer['steps']

            self.check_dates(query)


if __name__ == '__main__':
    unittest.main()
