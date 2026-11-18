"""Exact linear cycles across the Python, GMP and SQLite entry points."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
from random import Random
import subprocess
import tempfile
import unittest

from d0 import Pool
from d0_binary import tree_pack, tree_unpack
from l0_classify import classify_control
from l0_generic import GenericPlan, merge_snapshots
from l0_words import Ledger
from pid import Limits, decode
from test_l0_calendar_progress import native_session, request
from test_l0_generic_wire import native as native_wire, require_native_driver
from test_l0_total_regression import literal


L0 = Limits(max_depth=0)
FLAT_PID = 18446744073691105215
PAIR_PID = 18446744073706927082
TRIPLE_PID = 18446744073700349737
FLAT = decode(FLAT_PID, limits=L0)
PAIR = decode(PAIR_PID, limits=L0)
TRIPLE = decode(TRIPLE_PID, limits=L0)
ENTRY = (0, 0, 2, 3, 0, 1, 0, 2, 0)


def fueled(amount):
    return ENTRY[:1]+(amount,)+ENTRY[2:]


def after(steps, fuel):
    return (2, fuel-2*steps, 0, 4*steps+1, 0, 1, 0, 2, 0)


def snapshot(rows, width, depth):
    executable = require_native_driver()
    header = [width, len(rows)]
    for row in rows:
        for role in row:
            header.extend((len(role), *role))
    commands = ' '.join(map(str, header))+f'\nL {depth}\nX\nQ\n'
    run = subprocess.run([executable, '--session'], input=commands,
                         text=True, capture_output=True, timeout=25, check=True)
    return tree_unpack(bytes.fromhex(run.stdout.splitlines()[-1]))


class LinearPython(unittest.TestCase):
    def test_short_cold_query_keeps_local_solver(self):
        rows = decode(18446744073701249105, limits=L0)
        values = (0, 7, 0, 1009, 1048576, 1, 0, 7, 1009, 1009, 1009, 7)
        plan = GenericPlan(rows, len(values), ledger=Ledger())
        self.assertEqual(plan.run(values, 1025).values, literal(rows, values, 1025).values)
        self.assertEqual(plan.describe()['linear_depth'], 0)

    def test_plain_without_numeric_domain_and_huge_effective_delta(self):
        plan = GenericPlan(FLAT, 9, ledger=Ledger())
        self.assertIsNone(plan.certificate())
        self.assertTrue(plan.prepare_linear(depth=1))
        fuel = 1 << 4096
        stop = fuel//2
        self.assertEqual(plan.run(fueled(fuel), stop-1).values, after(stop-1, fuel))
        bounded = plan.run_bounded(fueled(fuel), stop-1, 1)
        self.assertEqual((bounded.status, bounded.steps), ('UP_TO', stop-1))
        result = plan.run(fueled(fuel), stop+100, 1)
        self.assertEqual((result.first_zero, result.values), (stop, after(stop, fuel)))
        first = plan.first_zero_global(fueled(fuel), 1)
        self.assertEqual((first.status, first.steps), ('FOUND', stop))
        self.assertEqual(plan.first_zero_global(fueled(fuel), 3).status, 'NEVER')

    def test_two_policy_admission_is_distinct_from_one_or_three(self):
        self.assertEqual(classify_control(PAIR, 9).label, 'CLOSED_NONFLAT')
        plan = GenericPlan(PAIR, 9, ledger=Ledger())
        self.assertFalse(plan.prepare_linear(depth=1))
        self.assertTrue(plan.prepare_linear(depth=2))
        self.assertFalse(GenericPlan(TRIPLE, 10, ledger=Ledger()).prepare_linear(depth=2))

    def test_full_bounded_and_unlimited_against_original_pcs(self):
        rng = Random(202611101624)
        for rows, depth in ((FLAT, 1), (PAIR, 2)):
            plan = GenericPlan(rows, 9, ledger=Ledger())
            self.assertTrue(plan.prepare_linear(depth=depth))
            before = plan._ledger.bytes
            for _ in range(7):
                values = tuple(rng.choice((0, 1, 2, 17, 129, 1 << 66)) for _ in range(9))
                for stop in (None, *range(9)):
                    for t in (0, 1, 17, 65, 257):
                        expected = literal(rows, values, t, stop)
                        got = plan.run(values, t, stop)
                        self.assertEqual((got.values, got.first_zero, got.steps),
                                         (expected.values, expected.first_zero, expected.steps))
                        if stop is not None:
                            z = plan.run_bounded(values, t, stop)
                            self.assertEqual(z.status == 'FOUND', expected.first_zero is not None)
                            if z.status == 'FOUND':
                                self.assertEqual(z.steps, expected.first_zero)
                    if stop is not None:
                        z = plan.first_zero_global(values, stop)
                        self.assertIsNotNone(z)
                        if expected.first_zero is not None:
                            self.assertEqual((z.status, z.steps), ('FOUND', expected.first_zero))
                        elif z.status == 'FOUND':
                            self.assertGreater(z.steps, 257)
            self.assertGreaterEqual(plan._ledger.bytes, before)

    def test_ledger_decline_preserves_bounded_evaluation(self):
        for nodes, cap in ((0, 8 << 20), (65536, 64)):
            ledger = Ledger(nodes, cap)
            plan = GenericPlan(FLAT, 9, ledger=ledger)
            self.assertFalse(plan.prepare_linear(depth=1))
            self.assertEqual(ledger.bytes, 0)
            self.assertEqual(plan.run(fueled(200), 257, 1).values, after(100, 200))

    def test_cache_merges_with_v4_and_rejects_invalid_depth_atomically(self):
        for rows, depth in ((FLAT, 1), (PAIR, 2)):
            old = GenericPlan(rows, 9).export()
            self.assertEqual(old[0], 4)
            warm = GenericPlan(rows, 9)
            self.assertTrue(warm.prepare_linear(depth=depth))
            saved = warm.export()
            self.assertEqual((saved[0], saved[-1]), (5, (depth,)))
            for left, right in ((old, saved), (saved, old)):
                merged = merge_snapshots(left, right, program=rows, width=9)
                restored = GenericPlan.restore(rows, 9, merged)
                self.assertEqual(restored.export()[-1], (depth,))
            ledger = Ledger()
            target = GenericPlan(rows, 9, ledger=ledger)
            with self.assertRaises(ValueError):
                target.load((*saved[:-1], (3,)))
            self.assertEqual((ledger.nodes, ledger.bytes, target.export()[0]), (0, 0, 4))


class LinearNative(unittest.TestCase):
    def test_short_cold_query_keeps_local_solver(self):
        rows = decode(18446744073692166745, limits=L0)
        values = (1, 0, 7, 2, 2, 2, 2, 0, 0)
        result, stats = native_session(rows, len(values), (request(1025, None, 0, values), 'S'))
        self.assertEqual(result[1:], (1025, *literal(rows, values, 1025).values))
        self.assertEqual(stats['linear_depth'], 0)

    def test_native_huge_and_budget(self):
        fuel = 1 << 4096
        t = fuel//2
        x = fueled(fuel)
        out = native_session(FLAT, 9, ('L 1', request(t-1, None, 0, x),
                                     request(t+10, 1, 0, x), request(t, 1, 2, x),
                                     request(t, 3, 2, x), 'S'))
        self.assertEqual(out[0]['depth'], 1)
        self.assertEqual(out[1], (1, t-1, *after(t-1, fuel)))
        self.assertEqual(out[2], (0, t, *after(t, fuel)))
        self.assertEqual(out[3], (0, t))
        self.assertEqual(out[4][0], 2)
        self.assertLess(out[5]['literal_passes'], 200)
        decline, state = native_session(FLAT, 9, ('L 1', 'S'), ledger=(0, 0))
        self.assertEqual((decline['linear'], state['ledger_bytes']), (0, 0))

    def test_pair_policies_all_stops(self):
        rng = Random(202611101655)
        cases = [(t, stop, tuple(rng.randrange(11) for _ in range(9)))
                 for t in (0, 1, 17, 65, 257) for stop in (None, *range(9))]
        out = native_session(PAIR, 9, ['L 1', 'L 2', *(request(t, stop, 0, x) for t, stop, x in cases)])
        self.assertEqual([o['depth'] for o in out[:2]], [0, 2])
        for (t, stop, values), actual in zip(cases, out[2:]):
            wanted = literal(PAIR, values, t, stop)
            self.assertEqual(actual[1:], (wanted.steps, *wanted.values))
            self.assertEqual(actual[0] == 0, wanted.first_zero is not None)
        self.assertFalse(native_session(TRIPLE, 10, ('L 2',))[0]['linear'])

    def test_wire_both_directions(self):
        for rows, depth in ((FLAT, 1), (PAIR, 2)):
            x = fueled(400)
            wanted = literal(rows, x, 1025, 1)
            python = GenericPlan(rows, 9)
            self.assertTrue(python.prepare_linear(depth=depth))
            raw = tree_unpack(tree_pack(python.export()))
            out, restored = native_wire(rows, x, 1025, 1, raw)
            self.assertEqual(out[1:], (wanted.steps, *wanted.values))
            self.assertEqual(restored[-1], (depth,))
            native = snapshot(rows, 9, depth)
            self.assertEqual(native[-1], (depth,))
            got = GenericPlan.restore(rows, 9, native).run(x, 1025, 1)
            self.assertEqual((got.steps, got.values), (wanted.steps, wanted.values))

    def test_sqlite_roundtrip_with_preexisting_cache_entries(self):
        from test_d0_sqlite import Native

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'l0.sqlite3'
            pool = Pool()
            other = pool.analyze(19, L0)
            other.apply((1,)*other.width, 11)
            analysis = pool.analyze(FLAT_PID, L0)
            word = next(part.word for part in analysis.parts if part.word.program == FLAT)
            self.assertTrue(word.generic().prepare_linear(depth=1))
            pair = pool.analyze(PAIR_PID, L0)
            pair_word = next(part.word for part in pair.parts if part.word.program == PAIR)
            self.assertTrue(pair_word.generic().prepare_linear(depth=2))
            pool.save(path)
            fuel = 1 << 255
            with Native() as native:
                native.request('load '+str(path))
                meta = native.request(f'analyze {FLAT_PID} 0 - - -')
                args = ' '.join(map(str, fueled(fuel)))
                result = native.request(f"firstzeroglobal {meta['id']} 1 9 {args}")
                self.assertEqual((result['status'], result['steps']), ('FOUND', fuel//2))
                meta = native.request(f'analyze {PAIR_PID} 0 - - -')
                expected = literal(PAIR, (1,)*9, 257)
                result = native.request(f"applyl0 {meta['id']} 257 9 "+' '.join('1'*9))
                self.assertEqual(result['values'], list(expected.values))
                native.request('save '+str(path))
            loaded = Pool(path)
            proof = loaded.analyze(FLAT_PID, L0).first_zero_global(fueled(fuel), 1)
            self.assertEqual((proof.status, proof.steps), ('FOUND', fuel//2))
            self.assertEqual(loaded.analyze(19, L0).width, other.width)
            pair_word = next(part.word for part in loaded.analyze(PAIR_PID, L0).parts
                             if part.word.program == PAIR)
            self.assertEqual(pair_word.generic().export()[-1], (2,))


if __name__ == '__main__':
    unittest.main()
