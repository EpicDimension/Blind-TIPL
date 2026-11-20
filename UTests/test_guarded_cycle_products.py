"""State, STOP and SQLite regressions for ordered guarded cycle products."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from d0 import Pool
from d0_guarded import Flow
from d0_journal import Journal
from d0_sqlite import checkpoint
from native_test_paths import BUILD
from pid import decode, encode
from test_d0_guarded import L0D0, first_zero, literal, mask_of, matrix_tuple, matvec, remap
from test_d0_sqlite import Native


def growing_cycle():
    rows, values, starts = [], [], []
    start = 0
    for length in (5, 6, 7):
        starts.append(start)
        rows.append(((start+length-1,), (), (start+length,)))
        rows.extend(((start+i,), (), (start+i+1,)) for i in reversed(range(length-1)))
        rows.append(((start+length,), (), (start,)))
        values.extend([length]+[0]*length)
        start += length+1
    # An already positive receiver gains mass when both rings align. The
    # masks still rotate, but the numerical matrices need not commute.
    for source, receiver in zip(starts, starts[1:]):
        rows.extend((((source,), (receiver,), (start, start+1)),
                     ((start+1,), (), (receiver,)), ((start,), (), (source,))))
    values.extend((0, 0))
    pid, labels = encode(tuple(rows), limits=L0D0)
    return pid, decode(pid, limits=L0D0), remap(tuple(values), labels)


def suffix_only(flow, mask, count):
    if not count:
        return flow.pool._identity(flow.width)
    return flow._suffix_product(mask, count)


class GuardedCycleProducts(unittest.TestCase):
    def test_incremental_checkpoint_records_each_new_ordered_product(self):
        pid, program, values = growing_cycle()
        mask = mask_of(values)
        pool = Pool()
        pool._journal = journal = Journal(True)
        plan = pool.cook(pid, limits=L0D0)
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD) as directory:
            path = Path(directory)/'guard.sqlite3'
            for steps in (3, 210, 211, 421, 631):
                with self.subTest(steps=steps):
                    before = len(plan.flow.products)
                    with patch.object(journal, 'flow', wraps=journal.flow) as mark:
                        power = matrix_tuple(plan.power_for(mask, steps))
                    self.assertEqual(sum(call.args == (plan.flow, 88) for call in mark.call_args_list),
                                     len(plan.flow.products) - before)
                    self.assertGreater(checkpoint(pool, path)['written_bytes'], 0)
                    for programs in (None, [(pid, L0D0)]):
                        reopened = Pool().load(path, programs=programs).cook(pid, limits=L0D0)
                        with patch.object(Flow, '_cycle_chunks', side_effect=AssertionError('recomputed product')):
                            self.assertEqual(matrix_tuple(reopened.power_for(mask, steps)), power)
                    self.assertEqual(matvec(power, values), literal(program, values, steps))
                    retained = journal.retained
                    plan.power_for(mask, steps)
                    self.assertEqual(journal.retained, retained)
                    self.assertEqual(checkpoint(pool, path)['written_bytes'], 0)

    def test_ordered_wrap_and_variable_horizons(self):
        pid, program, values = growing_cycle()
        plan = Pool().cook(pid, limits=L0D0)
        horizons = (15, 16, 37, 167, 209, 210, 211, 419, 1031)
        for offset in (0, 19, 102, 209):
            initial = literal(program, values, offset)
            mask = mask_of(initial)
            route = plan.trajectory(mask)
            self.assertEqual(len(route.cycle), 210)
            self.assertFalse(route.prefix)
            npower = plan.universe(mask).cycle_matrix
            self.assertEqual(matvec(matrix_tuple(npower), initial), literal(program, initial, 210))
            for steps in horizons:
                with self.subTest(offset=offset, steps=steps):
                    expected = literal(program, initial, steps)
                    self.assertEqual(plan.apply(initial, steps), expected)
                    self.assertEqual(matvec(matrix_tuple(plan.power_for(mask, steps)), initial), expected)
            for variable in range(plan.width):
                self.assertEqual(plan.first_zero(mask, variable), first_zero(program, mask, variable))

    def test_new_products_resume_from_legacy_snapshot_in_both_engines(self):
        pid, program, values = growing_cycle()
        mask = mask_of(values)
        build = Path(__file__).resolve().parents[1]/'build'
        build.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=build) as directory:
            legacy = Path(directory)/'legacy.sqlite'
            native_file = Path(directory)/'native.sqlite'
            pool = Pool()
            plan = pool.cook(pid, limits=L0D0)
            with patch.object(Flow, 'product', suffix_only):
                self.assertEqual(plan.apply(values, 234), literal(program, values, 234))
            pool.save(legacy)
            for programs in (None, [(pid, L0D0)]):
                with self.subTest(programs=programs):
                    restored = Pool().load(legacy, programs=programs).cook(pid, limits=L0D0)
                    self.assertEqual(restored.apply(values, 345), literal(program, values, 345))
            for command in ('load', f'loadselectedlearned 1 {pid} 0 0 - -'):
                with self.subTest(command=command), Native('--in-process') as native:
                    native.request(f'{command} '+json.dumps(legacy.as_posix()))
                    handle = native.request(f'cook {pid} 0 0 - -')['id']
                    before = native.request('stats')
                    for steps in (234, 267, 345, 637):
                        expected = literal(program, values, steps)
                        self.assertEqual(native.apply(handle, values, steps), expected)
                        power = native.request(f'powerfor {handle} {mask} {steps}')['matrix']
                        self.assertEqual(matvec(power, values), expected)
                    for variable in range(len(values)):
                        self.assertEqual(native.request(f'firstzero {handle} {mask} {variable}')['step'],
                                         first_zero(program, mask, variable))
                    self.assertEqual(native.request('stats')['successor_computations'],
                                     before['successor_computations'])
                    native.request('save '+json.dumps(native_file.as_posix()))
            for programs in (None, [(pid, L0D0)]):
                with self.subTest(programs=programs):
                    reopened = Pool().load(native_file, programs=programs).cook(pid, limits=L0D0)
                    self.assertEqual(reopened.apply(values, 637), literal(program, values, 637))
                    for variable in range(len(values)):
                        self.assertEqual(reopened.first_zero(mask, variable), first_zero(program, mask, variable))


if __name__ == '__main__':
    unittest.main()
