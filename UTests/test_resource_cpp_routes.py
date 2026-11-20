"""Native route canonicalization and degenerate numeric kernels."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from contextlib import closing
from itertools import product
from math import isqrt
from pathlib import Path
import sqlite3
import tempfile
import unittest

from d0 import Pool
from d0_binary import tree_unpack
from native_test_paths import BUILD
from test_d0_sqlite import Native
from test_hierarchy import native_query
from test_resources import L0, literal, periodic_resource, prepared


class NativeResourceRoutes(unittest.TestCase):
    def test_compact_numeric_observers_preserve_distinct_debits(self):
        a, b, tmp, duplicate, carry = range(5)
        reserves = range(5, 39)
        rows = []
        for reserve in reserves:
            source = a if reserve % 2 else b
            rows.extend((((source, reserve), (), (tmp,)), ((tmp,), (), (source,))))
        # Both banks keep growing through the same Fibonacci recurrence, but
        # the two observer rows consume different coordinates of that state.
        rows.extend((((a,), (), (duplicate, carry)), ((b,), (), (a,)),
                     ((duplicate,), (), (a,)), ((carry,), (), (b,))))
        initial = {a: 3, b: 2, tmp: 0, duplicate: 0, carry: 0}
        initial.update({reserve: (1 << 91) + (reserve % 3) * (1 << 90) + reserve
                        for reserve in reserves})
        plan, program, values, labels = prepared(rows, initial)
        vector = str(len(values))+' '+' '.join(map(str, values))
        with Native() as native:
            identifier = native.request(f'analyze {plan.pid} 0 - - -')['id']
            for turns in (16, 64, 128, 129, 130, 131):
                result = native.request(f'applyl0 {identifier} {turns} {vector}')
                self.assertEqual(tuple(result['values']), literal(program, values, turns))
            for reserve, expected in ((5, 130), (6, 129)):
                result = native.request(f'firstzeroknown {identifier} {labels[reserve]} {vector}')
                self.assertEqual(result['step'], expected)
            self.assertGreater(native.request('stats')['resource_nodes'], 0)

    def test_large_observers_share_only_equal_active_coefficients(self):
        a, b, tmp, carrier = range(4)
        rows = [((carrier,), (), (a, tmp)), ((tmp,), (), (carrier,))]
        reserves = range(4, 12)
        double = (((a,), (), (b, tmp)), ((b,), (), (a,)), ((tmp,), (), (a,)))
        rows.extend(double * 64)
        for reserve in reserves:
            if reserve == 8:
                rows.extend(double)
            rows.extend((((a, reserve), (), (tmp,)), ((tmp,), (), (a,))))
        rows.append(((a,), (), ()))
        initial = {a: 0, b: 0, tmp: 0, carrier: 1}
        initial.update(dict.fromkeys(reserves, ((1 << 65)+1)*11))
        plan, program, values, labels = prepared(tuple(rows), initial)
        checks = [(labels[4], 23), (labels[8], 12)]
        vector = str(len(values))+' '+' '.join(map(str, values))
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as folder:
            path = Path(folder)/'observer.sqlite'
            with Native() as native:
                identifier = native.request(f'analyze {plan.pid} 0 - - -')['id']
                for stop, step in checks:
                    self.assertEqual(native.request(f'firstzeroknown {identifier} {stop} {vector}')['step'], step)
                for horizon in (11, 12, 13, 22, 23, 24):
                    result = native.request(f'applyl0 {identifier} {horizon} {vector}')
                    self.assertEqual(tuple(result['values']), literal(program, values, horizon))
                self.assertGreater(native.request('stats')['resource_nodes'], 0)
                native.request(f'save "{path.as_posix()}"')
            restored = Pool(path).analyze(plan.pid, L0)
            for stop, step in checks:
                self.assertEqual(restored.first_zero(values, stop), step)

    def test_wide_short_resource_edges_stay_sparse_and_reopen_across_engines(self):
        raw, initial = periodic_resource((64,))
        initial[1] = 7
        plan, program, values, labels = prepared(raw, initial)
        stop = labels[1]
        horizon = 7
        states = [literal(program, values, step) for step in range(horizon+1)]
        first = next(step for step, state in enumerate(states) if not state[stop])
        self.assertEqual(first, 4)
        analyze = f'analyze {plan.pid} 0 - - -'

        def check_native(native, identifier):
            for bound in (first-1, first, horizon):
                elapsed = min(first, bound)
                answer = native_query(native, 'evaluatel0', identifier, values, bound, stop)
                self.assertEqual((tuple(answer['values']), answer['steps'], answer['terminated']),
                                 (states[elapsed], elapsed, first <= bound))
                if answer['terminated']:
                    self.assertEqual(answer['first_zero'], first)

        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            native_path, python_path = (Path(folder) / (name+'.sqlite') for name in ('native', 'python'))
            with Native('--in-process') as native:
                identifier = native.request(analyze)['id']
                answer = native_query(native, 'applyl0', identifier, values, horizon)
                self.assertEqual(tuple(answer['values']), states[horizon])
                cold = native.request('stats')
                self.assertGreater(cold['resource_nodes'], 0)
                self.assertLess(cold['resource_operators'], cold['resource_nodes'])
                native.request(f'save "{native_path.as_posix()}"')
                self.assertEqual(native.request('stats')['resource_operators'], cold['resource_operators'])
                check_native(native, identifier)

            for load in ('load', f'loadselectedlearned 1 {plan.pid} 0 - - -'):
                with self.subTest(load=load), Native('--in-process') as native:
                    native.request(f'{load} "{native_path.as_posix()}"')
                    restored = native.request('stats')
                    self.assertEqual(restored['resource_nodes'], cold['resource_nodes'])
                    self.assertEqual(restored['resource_operators'], cold['resource_operators'])
                    identifier = native.request(analyze)['id']
                    answer = native_query(native, 'applyl0', identifier, values, horizon)
                    self.assertEqual(tuple(answer['values']), states[horizon])
                    check_native(native, identifier)

            pool = Pool(native_path)
            self.assertGreater(pool.stats()['resource_operators'], 0)
            restored = pool.analyze(plan.pid, L0)
            self.assertEqual(restored.apply(values, horizon), states[horizon])
            result = restored.evaluate(values, horizon, stop_variable=stop)
            self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                             (states[first], first, first, True))
            pool.save(python_path)
            with Native('--in-process') as native:
                native.request(f'load "{python_path.as_posix()}"')
                identifier = native.request(analyze)['id']
                nodes = native.request('stats')['resource_nodes']
                self.assertEqual(nodes, cold['resource_nodes'])
                answer = native_query(native, 'applyl0', identifier, values, horizon)
                self.assertEqual(tuple(answer['values']), states[horizon])
                self.assertEqual(native.request('stats')['resource_nodes'], nodes)
                check_native(native, identifier)

    def test_wide_restored_blocks_preserve_sparse_edges_and_check_the_debit(self):
        from d0_binary import Reader, tree_pack
        from test_d0_sqlite import database, fingerprint

        rows, initial = periodic_resource((37,))
        initial[1] = 511
        plan, program, values, labels = prepared(rows, initial)
        stop, horizon = labels[1], 271
        expected = literal(program, values, horizon)
        at_stop = literal(program, values, 259)
        self.assertTrue(literal(program, values, 258)[stop])
        self.assertFalse(at_stop[stop])
        analyze = f'analyze {plan.pid} 0 - - -'

        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'blocks.sqlite'
            with Native('--in-process') as native:
                identifier = native.request(analyze)['id']
                self.assertEqual(tuple(native_query(native, 'applyl0', identifier, values, horizon)['values']),
                                 expected)
                native.request(f'save "{path.as_posix()}"')
            load = f'loadselectedlearned 1 {plan.pid} 0 - - - "{path.as_posix()}"'
            with Native('--in-process') as native:
                native.request(load)
                stats = native.request('stats')
                self.assertGreater(stats['resource_nodes'], 0)
                self.assertLess(stats['resource_operators'], stats['resource_nodes'])
                identifier = native.request(analyze)['id']
                answer = native_query(native, 'evaluatel0', identifier, values, horizon, stop)
                self.assertEqual((tuple(answer['values']), answer['steps'], answer['first_zero'],
                                  answer['terminated']), (at_stop, 259, 259, True))

            with database(path) as db:
                blocks = db.execute('SELECT key,value FROM d0_entries WHERE slot=103').fetchall()
                _, wire = max(blocks, key=lambda row: len(tree_unpack(row[0])[1]))
                operator = Reader(wire).u()
                blob, = db.execute('SELECT data FROM d0_objects WHERE kind=15 AND id=?',
                                   (operator,)).fetchone()
                version, matrix, debits = tree_unpack(blob)
                first = ((0, 1),) if debits[0] != ((0, 1),) else ((0, 2),)
                blob = tree_pack((version, matrix, (first, *debits[1:])))
                db.execute('UPDATE d0_objects SET hash=?,data=? WHERE id=?',
                           (fingerprint(blob), blob, operator))
            with Native('--in-process') as native:
                rejected = native.request(load, allow_error=True)
                self.assertIn('resource block operator differs', rejected['error'])

    def test_wide_restored_block_mixes_sparse_and_dense_edges(self):
        from d0_binary import matrix_unpack
        from test_nonrenewable import rotation

        hub, reserve, scratch, dense_phase, sparse_phase, clock_scratch = range(6)
        carriers = range(6, 38)
        first, second, second_scratch = range(38, 41)
        rows = [((hub, reserve), (), (scratch,)), ((scratch,), (), (hub,))]
        rows.extend(((source,), (dense_phase,), (hub,)) for source in carriers)
        for target in carriers:
            rows.extend((((hub,), (dense_phase,), (target, scratch)),
                         ((scratch,), (dense_phase,), (hub,))))
        rows.extend(rotation((dense_phase, sparse_phase), clock_scratch))
        # Keep the second clock in the same resource plan and make the sparse
        # mask the canonical start of the cycle.
        rows.extend((source, (hub,), target)
                    for source, _, target in rotation((first, second), second_scratch))
        initial = dict.fromkeys(range(41), 1)
        initial[reserve] = 10**100
        for empty in (scratch, dense_phase, clock_scratch, second, second_scratch):
            initial[empty] = 0
        plan, program, values, _ = prepared(rows, initial)
        horizon = 9
        expected = literal(program, values, horizon)
        analyze = f'analyze {plan.pid} 0 - - -'

        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'mixed-resource-block.sqlite'
            with Native('--in-process') as native:
                identifier = native.request(analyze)['id']
                actual = native_query(native, 'applyl0', identifier, values, horizon)
                self.assertEqual(tuple(actual['values']), expected)
                native.request(f'save "{path.as_posix()}"')
            with closing(sqlite3.connect(path)) as db:
                terms = {}
                for mask, value in db.execute('SELECT key,value FROM d0_entries WHERE slot=101'):
                    operator = tree_unpack(value)[3]
                    payload, = db.execute('SELECT data FROM d0_objects WHERE id=?', (operator,)).fetchone()
                    matrix = tree_unpack(payload)[1]
                    payload, = db.execute('SELECT data FROM d0_objects WHERE id=?', (matrix,)).fetchone()
                    coefficients = matrix_unpack(payload)
                    terms[tree_unpack(mask)[1]] = sum(bool(v) for row in coefficients for v in row)
                block_terms = {tuple(terms[mask] for mask in tree_unpack(key)[1])
                               for key, in db.execute('SELECT key FROM d0_entries WHERE slot=103')}
            self.assertIn((41, 1129), block_terms)

            for load in ('load', f'loadselectedlearned 1 {plan.pid} 0 - - -'):
                with self.subTest(load=load), Native('--in-process') as native:
                    native.request(f'{load} "{path.as_posix()}"')
                    self.assertEqual(native.request('stats')['resource_nodes'], 2)
                    identifier = native.request(analyze)['id']
                    actual = native_query(native, 'applyl0', identifier, values, horizon)
                    self.assertEqual(tuple(actual['values']), expected)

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
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as folder:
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
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as folder:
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
