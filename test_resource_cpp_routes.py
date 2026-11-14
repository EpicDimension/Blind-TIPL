"""Native route canonicalization and degenerate numeric kernels."""
from contextlib import closing
from itertools import product
from math import isqrt
from pathlib import Path
import sqlite3
import tempfile
import unittest

from d0 import Pool
from d0_binary import tree_unpack
from test_d0_sqlite import Native
from test_resources import L0, literal, periodic_resource, prepared


class NativeResourceRoutes(unittest.TestCase):
    def test_small_horizons_after_learning_a_huge_period_two_crossing(self):
        raw = (((0, 1), (), (3,)), ((3,), (), (0,)), ((0,), (), (4,)),
               ((2,), (), (0,)), ((4,), (), (2,)), ((5,), (), (0, 6)),
               ((6,), (), (5,)))
        fuel = (1 << 5000)+11
        plan, _, values, labels = prepared(raw, {0: 3, 1: fuel, 2: 5, 3: 0,
                                               4: 0, 5: 7, 6: 0})
        def spent(turns):
            count, odd = divmod(turns, 2)
            return 8*count+7*count*count+(3+7*count if odd else 0)
        count = (isqrt(64+28*fuel)-8)//14
        while spent(2*count) < fuel:
            count += 1
        first = 2*count-int(spent(2*count-1) >= fuel)
        with Native() as native:
            identifier = native.request(f'analyze {plan.pid} 0 - - -')['id']
            vector = str(len(values))+' '+' '.join(map(str, values))
            self.assertEqual(native.request(f'firstzeroknown {identifier} {labels[1]} {vector}')['step'], first)
            before = native.request('stats')
            for turns in (3, 4, 7, 31, 127, 128, 129, 1000):
                count, odd = divmod(turns, 2)
                output = {0: 5+7*(count+1) if odd else 3+7*count,
                          2: 3+7*count if odd else 5+7*count,
                          1: fuel-spent(turns), 3: 0, 4: 0, 5: 7, 6: 0}
                expected = tuple(output[v] for v in sorted(labels, key=labels.get))
                self.assertEqual(tuple(native.request(f'applyl0 {identifier} {turns} {vector}')['values']), expected)
            after = native.request('stats')
            for key in ('words', 'recipes', 'word_compiles', 'resource_nodes'):
                self.assertEqual(before[key], after[key])

    def test_all_cycle_phases_share_one_saved_canonical_cycle(self):
        raw, original = periodic_resource((3, 5))
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent/'build') as folder:
            path = Path(folder)/'phases.sqlite3'
            with Native() as native:
                for first, second in product(range(3), range(5)):
                    initial = dict(original)
                    initial[1] = 100003
                    for i in range(3):
                        initial[4+i] = int(i == first)
                    for i in range(5):
                        initial[8+i] = int(i == second)
                    plan, program, values, labels = prepared(raw, initial)
                    identifier = native.request(f'analyze {plan.pid} 0 - - -')['id']
                    vector = str(len(values))+' '+' '.join(map(str, values))
                    for turns in (7, 31, 113):
                        result = native.request(f'applyl0 {identifier} {turns} {vector}')
                        self.assertEqual(tuple(result['values']), literal(program, values, turns))
                    result = native.request(f'firstzeroknown {identifier} {labels[1]} {vector}')
                    self.assertEqual(result['step'], 50005)
                native.request('save "'+path.as_posix()+'"')
            with closing(sqlite3.connect(path)) as db:
                edges = {tree_unpack(k): tree_unpack(v) for k, v in
                         db.execute('SELECT key,value FROM d0_entries WHERE slot=101')}
                cycles = []
                for key, in db.execute('SELECT key FROM d0_entries WHERE slot=103'):
                    active, masks = tree_unpack(key)
                    if (masks and len(set(masks)) == len(masks) and
                            edges[active, masks[-1]][1] == masks[0]):
                        self.assertEqual(masks[0], min(masks))
                        cycles.append((active, masks))
                self.assertEqual(len(cycles), 1)
            with Native() as native:
                native.request('load "'+path.as_posix()+'"')
                identifier = native.request(f'analyze {plan.pid} 0 - - -')['id']
                result = native.request(f'applyl0 {identifier} 113 {vector}')
                self.assertEqual(tuple(result['values']), literal(program, values, 113))

    def test_only_a_reserve_positive_leaves_an_empty_numeric_kernel(self):
        raw = (((0, 1), (3,), (2,)), ((2,), (), (0,)))
        plan, _, values, labels = prepared(raw, {0: 0, 1: 1 << 5000, 2: 0, 3: 0})
        turns = 1 << 6000
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent/'build') as folder:
            path = Path(folder)/'empty-kernel.sqlite3'
            with Native() as native:
                identifier = native.request(f'analyze {plan.pid} 0 - - -')['id']
                vector = str(len(values))+' '+' '.join(map(str, values))
                self.assertEqual(tuple(native.request(f'applyl0 {identifier} {turns} {vector}')['values']), values)
                self.assertIsNone(native.request(f'firstzeroknown {identifier} {labels[1]} {vector}')['step'])
                native.request('save "'+path.as_posix()+'"')
            restored = Pool(path).analyze(plan.pid, L0)
            self.assertEqual(restored.apply(values, turns), values)
            self.assertIsNone(restored.first_zero(values, labels[1]))
            with Native() as native:
                native.request('load "'+path.as_posix()+'"')
                identifier = native.request(f'analyze {plan.pid} 0 - - -')['id']
                self.assertEqual(tuple(native.request(f'applyl0 {identifier} {turns} {vector}')['values']), values)


if __name__ == '__main__':
    unittest.main()
