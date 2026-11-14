"""Forced all-input flat recipes: Python, GMP and independent original PCs."""
import json
import os
import subprocess
import unittest

from d0_binary import tree_unpack
from l0_flat import FlatPlan, FlatUnavailable
from l0_generic import GenericPlan
from test_l0_generic_wire import require_native_driver
from test_l0_total_regression import cases, literal, random_cases


class ForcedFlat(unittest.TestCase):
    def setUp(self):
        self.process = subprocess.Popen([require_native_driver(), '--protocol'], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        encoding='ascii', text=True, bufsize=1)

    def tearDown(self):
        self.process.stdin.close()
        self.process.stdin = None
        output, error = self.process.communicate(timeout=30)
        self.assertEqual(self.process.returncode, 0, error)
        self.assertEqual(output, '')
        self.assertEqual(error, '')

    def query(self, rows, values, horizon, stop, bounded=False):
        args = [len(values), len(rows), horizon, -1 if stop is None else stop, 5 if bounded else 4]
        for row in rows:
            for role in row:
                args.extend((len(role), *role))
        args.extend(values)
        self.process.stdin.write(' '.join(map(str, args))+'\n')
        self.process.stdin.flush()
        result = tuple(map(int, self.process.stdout.readline().split()))
        self.assertTrue(result)
        snapshot = tree_unpack(bytes.fromhex(self.process.stdout.readline().strip()))
        admitted = int(self.process.stdout.readline())
        return result, snapshot, admitted

    def test_directed_and_random_full_state_all_stops(self):
        count = int(os.environ.get('L0_FLAT_CASES', 160))
        admitted = 0
        for case in (*cases(), *random_cases(202610220024, count)):
            try:
                python = FlatPlan(case.rows, len(case.values))
            except FlatUnavailable:
                continue
            admitted += 1
            for horizon in (0, 1, 17, 129):
                for stop in (None, *range(len(case.values))):
                    expected = literal(case.rows, case.values, horizon, stop)
                    got, snapshot, closed = self.query(case.rows, case.values, horizon, stop)
                    self.assertEqual(closed, 1, (case.rows, snapshot))
                    self.assertEqual(got[1:], (expected.steps, *expected.values), (case, horizon, stop))
                    py = python.run(case.values, horizon, stop)
                    self.assertEqual((py.steps, py.values), (expected.steps, expected.values))
                    restored = GenericPlan.restore(case.rows, len(case.values), snapshot)
                    again = restored.run(case.values, horizon, stop)
                    self.assertEqual((again.steps, again.values), (expected.steps, expected.values))
                    if stop is not None:
                        zero, _, closed = self.query(case.rows, case.values, horizon, stop, True)
                        self.assertEqual(closed, 1)
                        self.assertEqual(zero[0] == 0, expected.status == 'FOUND')
                        if expected.status == 'FOUND':
                            self.assertEqual(zero[1], expected.steps)
        self.assertGreater(admitted, count//3)

    def test_huge_dead_observer_and_persistent_big_survivor(self):
        rows = (((0, 1), (), (2,)), ((3,), (), (4, 5)),
                ((4,), (), (3,)), ((5,), (), (3,)),
                ((3,), (1,), ()), ((2,), (), (1,)))
        count = (1 << 4096)+31337
        for tail in ((), (1 << 8192,)):
            values = (count, 1, 0, 1, 0, 0)+tail
            for stop in (None, 3):
                got, snapshot, admitted = self.query(rows, values, count+1, stop)
                self.assertEqual(admitted, 1)
                self.assertEqual(got[1:], (count+1, 0, 1, 0, 0, 0, 0, *tail))
                loaded = GenericPlan.restore(rows, len(values), snapshot)
                self.assertEqual(loaded.run(values, count+1, stop).values, (0, 1, 0, 0, 0, 0)+tail)


if __name__ == '__main__':
    unittest.main()
