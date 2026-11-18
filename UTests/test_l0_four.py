"""Acceptance tests for phase weights and higher-degree L0 calendars."""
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
from l0_generic import GenericPlan, merge_snapshots
from l0_words import Ledger
from pid import Limits, decode
from test_l0_calendar_progress import native_session, request
from test_l0_generic_wire import native as native_wire, require_native_driver
from test_l0_total_regression import literal


L0 = Limits(max_depth=0)
STRICT = (18446744073676770132, 1, 0)
STRICT_PREFIX = (18446744073688471714, 1, 0)
WEAK = (18446744073681279914, 2, 0)
QUADRATIC = (18446744073676157125, 2, 1)
QUADRATIC_PAIR = (18446744073683913277, 2, 2)
GEOMETRIC = (18446744073676166845, 3, 1)
GEOMETRIC_PAIR = (18446744073705208700, 3, 2)
GROUPS = (STRICT, STRICT_PREFIX, WEAK, QUADRATIC, QUADRATIC_PAIR, GEOMETRIC, GEOMETRIC_PAIR)


def program(pid):
    rows = decode(pid, limits=L0)
    width = 1+max(v for row in rows for role in row for v in role)
    return rows, width


def admit(plan, kind, depth):
    return plan.prepare_extended(depth, kind) if depth else plan.prepare_phase(kind)


def command(kind, depth):
    return f'E {depth} {kind}' if depth else f'F {kind}'


def native_snapshot(rows, width, kind, depth):
    executable = require_native_driver()
    header = [width, len(rows)]
    for row in rows:
        for role in row:
            header.extend((len(role), *role))
    data = ' '.join(map(str, header))+f'\n{command(kind, depth)}\nX\nQ\n'
    response = subprocess.run([executable, '--session'], input=data,
                              text=True, capture_output=True, timeout=45, check=True)
    return tree_unpack(bytes.fromhex(response.stdout.splitlines()[-1]))


QUADRATIC_DEBIT = (((0,), (), (1, 2)), ((1,), (), (0,)), ((2,), (), (3, 8)),
                   ((3,), (), (2,)), ((7, 8), (), ()))
QUADRATIC_OBSERVER = (((0,), (), (1, 2)), ((1,), (), (0,)), ((2,), (), (3, 4)),
                      ((3,), (), (2,)), ((4,), (), (5, 6)), ((5,), (), (4,)), ((7, 8), (), ()))
TERMINAL_DOUBLING = (((0,), (), (1, 2)), ((1,), (), (0,)), ((2,), (), (0,)), ((3, 4), (), ()))


def debit(n):
    fuel = n*(n+4)
    return (2, 0, 3, 0, 0, 0, 0, fuel, 0)


def debit_after(n):
    return (2, 0, 3+2*n, 0, 0, 0, 0, 0, 0)


def observer_after(n):
    triangle = n*(n+1)//2
    tetrahedron = n*(n+1)*(n+2)//6
    return (2, 0, 3+2*n, 0, 5+3*n+2*triangle, 0, 7+5*n+3*triangle+2*tetrahedron, 0, 6)


class FourPython(unittest.TestCase):
    def test_censal_admission_and_original_pc_oracle(self):
        rng = Random(202611102137)
        for pid, kind, depth in GROUPS:
            with self.subTest(pid=pid):
                rows, width = program(pid)
                plan = GenericPlan(rows, width, ledger=Ledger())
                self.assertTrue(admit(plan, kind, depth))
                entries = [tuple(range(1, width+1))]
                entries.extend(tuple(rng.choice((0, 1, 2, 19, 107, 1 << 65)) for _ in range(width))
                               for _ in range(3))
                for values in entries:
                    for stop in (None, *range(width)):
                        for t in (0, 1, 2, 17, 65, 257):
                            want = literal(rows, values, t, stop)
                            got = plan.run(values, t, stop)
                            self.assertEqual((got.values, got.first_zero, got.steps),
                                             (want.values, want.first_zero, want.steps))
                            if stop is not None:
                                date = plan.run_bounded(values, t, stop)
                                self.assertEqual(date.status == 'FOUND', want.first_zero is not None)
                                if date.status == 'FOUND':
                                    self.assertEqual(date.steps, want.first_zero)
                        if stop is not None:
                            date = plan.first_zero_global(values, stop)
                            self.assertIsNotNone(date)
                            if want.first_zero is not None:
                                self.assertEqual((date.status, date.steps), ('FOUND', want.first_zero))
                            elif date.status == 'FOUND':
                                self.assertGreater(date.steps, 257)

    def test_strict_exponential_drain_and_weak_periodic_core(self):
        rows, width = program(STRICT[0])
        plan = GenericPlan(rows, width)
        self.assertTrue(admit(plan, *STRICT[1:]))
        k = 513
        values = (3**k, 1, 0, 0, 0, 1)
        self.assertEqual(literal(rows, (3**8, 1, 0, 0, 0, 1), 10, 0).first_zero, 9)
        first = plan.first_zero_global(values, 0)
        self.assertEqual((first.status, first.steps), ('FOUND', k+1))
        rows, width = program(WEAK[0])
        plan = GenericPlan(rows, width)
        self.assertTrue(admit(plan, *WEAK[1:]))
        values = (1, 2, 3, 4, 5, 6)
        self.assertIsNone(literal(rows, values, 100, 0).first_zero)
        self.assertEqual(plan.first_zero_global(values, 0).status, 'NEVER')

    def test_quadratic_stop_and_cubic_output(self):
        n = 1 << 2048
        plan = GenericPlan(QUADRATIC_DEBIT, 9)
        self.assertTrue(plan.prepare_extended(1, 2))
        first = plan.first_zero_global(debit(n), 7)
        self.assertEqual((first.status, first.steps), ('FOUND', n))
        self.assertEqual(plan.run_bounded(debit(n), n-1, 7).status, 'UP_TO')
        result = plan.run(debit(n), n+2, 7)
        self.assertEqual((result.first_zero, result.values), (n, debit_after(n)))
        plan = GenericPlan(QUADRATIC_OBSERVER, 9)
        self.assertTrue(plan.prepare_extended(1, 2))
        x = (2, 0, 3, 0, 5, 0, 7, 11, 17)
        self.assertEqual(literal(QUADRATIC_OBSERVER, x, 23).values, observer_after(23))
        self.assertEqual(plan.run(x, n).values, observer_after(n))

    def test_terminal_doubling_does_not_construct_exponential_output(self):
        n = 1 << 4096
        plan = GenericPlan(TERMINAL_DOUBLING, 5)
        self.assertTrue(plan.prepare_extended(1, 3))
        values = (3, 0, 0, 11, 7)
        for z in (plan.first_zero_global(values, 0), plan.run_bounded(values, n, 0)):
            self.assertEqual(z.status, 'NEVER')
        self.assertEqual(plan.run_bounded(values, n, 4).steps, 1)
        self.assertEqual(plan.run(values, 129).values, (3 << 129, 0, 0, 4, 0))

    def test_versions_and_atomic_bad_extension(self):
        for pid, kind, depth in (STRICT, WEAK, QUADRATIC_PAIR, GEOMETRIC):
            rows, width = program(pid)
            cold = GenericPlan(rows, width).export()
            self.assertEqual(cold[0], 4)
            plan = GenericPlan(rows, width)
            self.assertTrue(admit(plan, kind, depth))
            saved = plan.export()
            self.assertEqual(saved[0], 6)
            merged = merge_snapshots(cold, saved, program=rows, width=width)
            self.assertEqual(GenericPlan.restore(rows, width, merged).export()[-1], saved[-1])
            ledger = Ledger()
            target = GenericPlan(rows, width, ledger=ledger)
            with self.assertRaises(ValueError):
                target.load((*saved[:-1], (8, 0, (), 0, 0)))
            self.assertEqual((ledger.nodes, ledger.bytes, target.export()[0]), (0, 0, 4))
            empty = GenericPlan(rows, width, ledger=Ledger(0, 0))
            self.assertFalse(admit(empty, kind, depth))

    def test_merging_v5_and_v6_preserves_both_proofs(self):
        rows = (((0, 1), (), (2,)),)
        linear, strict = GenericPlan(rows, 3), GenericPlan(rows, 3)
        self.assertTrue(linear.prepare_linear(depth=1))
        self.assertTrue(strict.prepare_phase(1))
        self.assertEqual((linear.export()[0], strict.export()[0]), (5, 6))
        data = merge_snapshots(linear.export(), strict.export(), program=rows, width=3)
        self.assertEqual((data[0], data[5], data[-1][0]), (6, (1,), 1))
        self.assertEqual(GenericPlan.restore(rows, 3, data).run((7, 3, 0), 257).values,
                         (4, 0, 3))

    def test_forged_phase_weights_are_rejected(self):
        rows, width = program(STRICT[0])
        plan = GenericPlan(rows, width)
        self.assertTrue(plan.prepare_phase(1))
        data = plan.export()
        kind, prefix, weights, quadratic, geometric = data[-1]
        forged = (*data[:-1], (kind, prefix, tuple((0,)*width for _ in weights), quadratic, geometric))
        ledger = Ledger()
        target = GenericPlan(rows, width, ledger=ledger)
        with self.assertRaises(ValueError):
            target.load(forged)
        self.assertEqual((ledger.nodes, ledger.bytes, target.export()[0]), (0, 0, 4))


class FourNative(unittest.TestCase):
    def test_censal_admission_full_state_and_stop(self):
        for pid, kind, depth in GROUPS:
            with self.subTest(pid=pid):
                rows, width = program(pid)
                values = tuple(range(1, width+1))
                cases = [(t, stop) for t in (0, 1, 2, 17, 257) for stop in (None, *range(width))]
                out = native_session(rows, width, [command(kind, depth),
                    *(request(t, stop, 0, values) for t, stop in cases),
                    *(request(0, stop, 2, values) for stop in range(width))])
                self.assertTrue(out[0]['admitted'])
                for (t, stop), got in zip(cases, out[1:]):
                    want = literal(rows, values, t, stop)
                    self.assertEqual(got[1:], (want.steps, *want.values))
                    self.assertEqual(got[0] == 0, want.first_zero is not None)
                for stop, got in enumerate(out[1+len(cases):]):
                    want = literal(rows, values, 257, stop)
                    self.assertNotEqual(got[0], 3)
                    if want.first_zero is not None:
                        self.assertEqual(got, (0, want.first_zero))
                    elif got[0] == 0:
                        self.assertGreater(got[1], 257)

    def test_huge_native_dates_and_outputs(self):
        rows, width = program(STRICT[0])
        k = 513
        out = native_session(rows, width, ('F 1', request(0, 0, 2, (3**k, 1, 0, 0, 0, 1))))
        self.assertTrue(out[0]['admitted'])
        self.assertEqual(out[1], (0, k+1))
        n = 1 << 2048
        out = native_session(QUADRATIC_DEBIT, 9, ('E 1 2', request(n+2, 7, 0, debit(n)),
                                                   request(0, 7, 2, debit(n))))
        self.assertTrue(out[0]['admitted'])
        self.assertEqual(out[1:], [(0, n, *debit_after(n)), (0, n)])
        x = (2, 0, 3, 0, 5, 0, 7, 11, 17)
        out = native_session(QUADRATIC_OBSERVER, 9, ('E 1 2', request(n, None, 0, x)))
        self.assertTrue(out[0]['admitted'])
        self.assertEqual(out[1], (1, n, *observer_after(n)))
        x = (3, 0, 0, 11, 7)
        out = native_session(TERMINAL_DOUBLING, 5, ('E 1 3', request(n, 0, 1, x), request(0, 0, 2, x)))
        self.assertTrue(out[0]['admitted'])
        self.assertEqual([v[0] for v in out[1:]], [2, 2])

    def test_wire_in_both_directions(self):
        for pid, kind, depth in (STRICT, WEAK, QUADRATIC_PAIR, GEOMETRIC):
            rows, width = program(pid)
            x = tuple(range(1, width+1))
            plan = GenericPlan(rows, width)
            self.assertTrue(admit(plan, kind, depth))
            expected = literal(rows, x, 257, 0)
            result, returned = native_wire(rows, x, 257, 0, tree_unpack(tree_pack(plan.export())))
            self.assertEqual(result[1:], (expected.steps, *expected.values))
            self.assertEqual(returned[0], 6)
            saved = native_snapshot(rows, width, kind, depth)
            self.assertEqual(saved[0], 6)
            restored = GenericPlan.restore(rows, width, saved).run(x, 257, 0)
            self.assertEqual((restored.steps, restored.values), (expected.steps, expected.values))

    def test_forged_phase_weights_are_rejected(self):
        rows, width = program(STRICT[0])
        plan = GenericPlan(rows, width)
        self.assertTrue(plan.prepare_phase(1))
        data = plan.export()
        kind, prefix, weights, quadratic, geometric = data[-1]
        forged = (*data[:-1], (kind, prefix, tuple((0,)*width for _ in weights), quadratic, geometric))
        with self.assertRaisesRegex(AssertionError, 'proof failed'):
            native_wire(rows, (1,)*width, 257, 0, forged)

    def test_sqlite_both_engines(self):
        from test_d0_sqlite import Native

        fixtures = (STRICT, WEAK, QUADRATIC_PAIR, GEOMETRIC_PAIR)
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder)/'four.sqlite3'
            pool = Pool()
            for pid, kind, depth in fixtures:
                rows, _ = program(pid)
                analysis = pool.analyze(pid, L0)
                part = next(part for part in analysis.parts if part.word.program == rows)
                self.assertTrue(admit(part.word.generic(), kind, depth))
            pool.save(db)
            with Native() as native:
                native.request('load '+str(db))
                for pid, _, _ in fixtures:
                    rows, width = program(pid)
                    meta = native.request(f'analyze {pid} 0 - - -')
                    values = tuple(range(1, width+1))
                    arg = ' '.join(map(str, values))
                    got = native.request(f"applyl0 {meta['id']} 257 {width} {arg}")
                    self.assertEqual(got['values'], list(literal(rows, values, 257).values))
                native.request('save '+str(db))
            restored = Pool(db)
            for pid, _, _ in fixtures:
                rows, _ = program(pid)
                part = next(part for part in restored.analyze(pid, L0).parts if part.word.program == rows)
                self.assertEqual(part.word.generic().export()[0], 6)


if __name__ == '__main__':
    unittest.main()
