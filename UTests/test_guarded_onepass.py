"""One pass uses its exact lazy leaf without cooking iteration machinery."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from d0 import Pool
from d0_guarded import Flow, GuardedD0
from test_d0_guarded import CYCLE_RAW, DOUBLE_RAW, MUTABLE_RAW, WITNESS_RAW, literal


def make(word):
    width = 1+max(v for row in word for role in row for v in role)
    pool = Pool()
    flow = Flow(pool, word, width)
    pool._guard_flows[word, width] = flow
    return pool, flow, GuardedD0(pool, flow)


class GuardedOnePassTests(unittest.TestCase):
    def test_native_short_mapped_state_reuses_shared_guard_parts_after_reopen(self):
        from pid import decode, encode
        from test_d0_sqlite import BUILD, Native
        from test_hierarchy import native_query
        from test_l0_total_regression import literal as stopped

        rows = (((0,), (5,), (1, 2)), ((1,), (5,), (3,)), ((2,), (5,), (3,)),
                ((4,), (5,), (6, 7)), ((6,), (5,), (8,)), ((7,), (5,), (8,)),
                ((9,), (5,), (10, 11)), ((10,), (5,), (12,)), ((11,), (5,), (12, 13)))
        pid, names = encode(rows, index_to_name=True)
        rows = decode(pid)
        values = tuple(tuple(0 if v == 4 else n for v in names)
                       for n in (2, (1 << 64)-1, 1 << 105))
        values += (tuple(0 if v == 5 else 1 for v in names),
                   tuple(0 if v < 9 else v+1 for v in names))
        index = names.index(9)

        def exercise(native, horizons):
            analysis = native.request(f'analyze {pid}')
            self.assertEqual(analysis['width'], 14)
            for t in horizons:
                for entry in values:
                    want = stopped(rows, entry, t, index)
                    result = native_query(native, 'applyl0', analysis['id'], entry, t)
                    self.assertEqual(tuple(result['values']), literal(rows, entry, t))
                    result = native_query(native, 'evaluatel0', analysis['id'], entry, t, index)
                    self.assertEqual((tuple(result['values']), result['steps'], result['terminated']),
                                     (want.values, want.steps, want.first_zero is not None))

        with tempfile.TemporaryDirectory(dir=BUILD, prefix='native-mapped-') as folder:
            path = Path(folder)/'cache.sqlite3'
            with Native() as native:
                exercise(native, (1, 1, 0, 2))
                native.request(f'save "{path.as_posix()}"')
            restored = Pool().load(path, programs=[pid])
            for entry in values:
                self.assertEqual(restored.analyze(pid).apply(entry, 1), literal(rows, entry, 1))
            restored.save(path)
            with Native() as native:
                native.request(f'load "{path.as_posix()}"')
                exercise(native, (1, 2))
                stats = native.request('stats')
                exercise(native, (1, 1, 2))
                self.assertEqual(native.request('stats')['successor_computations'],
                                 stats['successor_computations'])
                self.assertEqual(native.request('stats')['symbolic_states'], stats['symbolic_states'])

    def test_native_onepass_open_cache_and_sqlite_continuation(self):
        from pid import Limits, encode
        from test_d0_sqlite import Native
        root = Path(__file__).resolve().parents[1]/'build'
        with tempfile.TemporaryDirectory(dir=root, prefix='native-onepass-') as folder:
            for index, word in enumerate((CYCLE_RAW, DOUBLE_RAW, MUTABLE_RAW, WITNESS_RAW)):
                number, labels = encode(word, limits=Limits(max_depth=0, max_deltas=0))
                width = len(labels)
                renamed = tuple(tuple(tuple(labels[v] for v in role) for role in row) for row in word)
                path = Path(folder)/('cache_'+str(index)+'.sqlite3')
                with Native() as native:
                    handle = native.request(f'cook {number} 0 0 - -')['id']
                    for mask in range(1 << width):
                        values = tuple(i+1 if mask >> i & 1 else 0 for i in range(width))
                        self.assertEqual(native.apply(handle, values, 1), literal(renamed, values, 1))
                    native.request('save '+str(path))
                loaded = Pool(path)
                prepared = loaded.cook(number, limits=Limits(max_depth=0, max_deltas=0))
                values = tuple(range(1, width+1))
                self.assertEqual(tuple(prepared.apply(values, 129)), literal(renamed, values, 129))

    def test_all_faces_need_no_iteration_plan_or_products(self):
        for word in (CYCLE_RAW, DOUBLE_RAW, MUTABLE_RAW, WITNESS_RAW):
            pool, flow, plan = make(word)
            with patch.object(GuardedD0, 'finite_plan', side_effect=AssertionError('T1 finite cooking')):
                for mask in range(1 << plan.width):
                    values = tuple(i+1 if mask & (1 << i) else 0 for i in range(plan.width))
                    self.assertEqual(tuple(plan.apply(values, 1)), literal(word, values, 1))
            self.assertFalse(flow.products)
            self.assertIsNone(plan._finite)
            self.assertTrue(all(state.certificate is None for state in flow.states.values()))

    def test_hot_onepass_reuses_leaf_and_preserves_validation(self):
        _, flow, plan = make(MUTABLE_RAW)
        values = (7, 3, 1, 5)
        expected = literal(MUTABLE_RAW, values, 1)
        self.assertEqual(tuple(plan.apply(values, 1)), expected)
        revision = flow.revision
        with patch.object(Flow, '_state', side_effect=AssertionError('hot T1 symbolic recooking')):
            self.assertEqual(tuple(plan.apply(values, 1)), expected)
        self.assertEqual(flow.revision, revision)
        self.assertFalse(flow.products)
        for data, count in ((values[:-1], 1), ((True, 3, 1, 5), 1), (values, -1)):
            with self.subTest(data=data, count=count), self.assertRaises((TypeError, ValueError)):
                plan.apply(data, count)

    def test_numeric_faces_project_only_dependencies_of_the_guards(self):
        word = (((3,), (), ()), ((0,), (), (3,)), ((1,), (3,), (2,)),
                ((4,), (), (5,)), ((6,), (), (7,)))
        _, flow, plan = make(word)
        for mask in range(1 << plan.width):
            values = tuple(i+1 if mask & (1 << i) else 0 for i in range(plan.width))
            self.assertEqual(plan.apply(values, 1), literal(word, values, 1))
        self.assertEqual(set(flow.resolved), {0, 1})
        # A trajectory still needs its full starting mask and successor.
        orbit = plan.trajectory(255)
        self.assertEqual(orbit.start, 255)
        self.assertEqual(orbit.mask_after(1), 172)
        self.assertIn(255, flow.resolved)

    def test_sqlite_restores_open_faces_and_materialized_t1_without_products(self):
        root = Path(__file__).resolve().parents[1]/'build'
        with tempfile.TemporaryDirectory(dir=root, prefix='guarded-onepass-') as folder:
            path = Path(folder)/'state.sqlite3'
            pool, flow, plan = make(CYCLE_RAW)
            initial = (1, 2, 3, 4, 5, 6)
            expected = literal(CYCLE_RAW, initial, 1)
            self.assertEqual(tuple(plan.apply(initial, 1)), expected)
            self.assertFalse(flow.products)
            pool.save(path)
            loaded = Pool(path)
            restored = next(iter(loaded._guard_flows.values()))
            copy = GuardedD0(loaded, restored)
            with patch.object(GuardedD0, 'finite_plan', side_effect=AssertionError('loaded T1 cooking')):
                self.assertEqual(tuple(copy.apply(initial, 1)), expected)
            self.assertFalse(restored.products)
            following = (1, 0, 0, 0, 0, 0)
            self.assertEqual(tuple(copy.apply(following, 17)), literal(CYCLE_RAW, following, 17))
            loaded.save(path)
            second = Pool(path)
            restored = next(iter(second._guard_flows.values()))
            self.assertEqual(tuple(GuardedD0(second, restored).apply(initial, 129)),
                             literal(CYCLE_RAW, initial, 129))


if __name__ == '__main__':
    unittest.main()
