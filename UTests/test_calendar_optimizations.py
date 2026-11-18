"""Sparse ordered calendars versus independent instruction-by-instruction work."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import random
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from d0 import Pool
from d0_sqlite import load, save
from finite_delta import FiniteDeltaPlan
from finite_d0 import FinitePlan
from nonrenewable import EventPlan
from pid import Limits, encode
from test_finite_delta import literal, mask, prepared, step, zero_times


def kernel(program, width, finite=None):
    cls = FiniteDeltaPlan if finite is None else FinitePlan
    plan = cls.__new__(cls)
    plan.word = SimpleNamespace(program=program, width=width)
    plan._consumed = sum(1 << v for v in {v for row in program for v in row[0]})
    plan._pass_readers = None if len(program) >= 64 else False
    plan.hits = {}
    if finite is None:
        plan._qindex = {v: v for v in range(width)}
    else:
        plan._finite_set = frozenset(finite)
    return plan


def scan(program, positive, finite=None):
    for pc, (sources, guards, targets) in enumerate(program):
        if not all(positive & (1 << v) for v in sources+guards):
            continue
        if len(sources) == 2 or finite is not None and pc in finite:
            return pc, positive
        positive &= ~(1 << sources[0])
        for target in targets:
            positive |= 1 << target
    return None, positive


def sparse_program(size=96):
    return (((0, 1), (), (2,)),)+tuple(((i,), (), (0,)) for i in range(3, size+2))


class CalendarOptimizationTests(unittest.TestCase):
    def test_original_order_wakes_forward_and_never_reexecutes_backwards(self):
        program = [((i+10,), (), ()) for i in range(100)]
        program[10], program[20], program[70] = ((0,), (), (1,)), ((1,), (), (0,)), ((0,), (), (2,))
        plan = kernel(tuple(program), 110)
        values = (3,)+(0,)*109
        expected, _ = step(program, values)
        self.assertEqual(plan._run(values, False), expected)
        self.assertEqual(expected[:3], (0, 0, 3))
        self.assertIsNotNone(plan._pass_readers)

    def test_guard_changes_are_checked_at_the_original_cut(self):
        program = [((i+10,), (), ()) for i in range(100)]
        program[10] = ((0,), (), (3,))
        program[30] = ((3,), (), (4,))
        program[40] = ((1,), (3,), (5,))
        program[60] = ((2,), (4,), (6,))
        plan = kernel(tuple(program), 110)
        values = (3, 2, 7)+(0,)*107
        self.assertEqual(plan._run(values, False), step(program, values)[0])

    def test_random_numeric_boolean_and_projected_passes(self):
        rng = random.Random(2026101903)
        for _ in range(160):
            width, size = rng.randrange(20, 50), rng.randrange(64, 140)
            rows = []
            for pc in range(size):
                variables = rng.sample(range(width), 6)
                ns, ng, nt = rng.choice((1, 1, 2)), rng.randrange(3), rng.randrange(3)
                rows.append((tuple(sorted(variables[:ns])),
                             tuple(sorted(variables[2:2+ng])), tuple(sorted(variables[4:4+nt]))))
            program = tuple(rows)
            values = [0]*width
            for v in rng.sample(range(width), rng.randrange(1, 5)):
                values[v] = rng.choice((1, 7, 2**257+3))
            values, positive = tuple(values), mask(values)
            plan = kernel(program, width)
            self.assertEqual(plan._run(values, False), step(program, values)[0])
            self.assertEqual(EventPlan._pass(plan, values), step(program, values)[0])
            self.assertEqual(plan._hybrid_pass(values, positive),
                             (step(program, values)[0], mask(step(program, values)[0])))
            self.assertEqual(plan._scan(positive), scan(program, positive))
            ordinary = tuple((row[0][:1], row[1], row[2]) for row in program)
            finite = frozenset(rng.sample(range(size), 3))
            plan = kernel(ordinary, width, finite)
            self.assertEqual(plan._scan(positive), scan(ordinary, positive, finite))

    def test_small_and_dense_words_do_not_build_an_index(self):
        for size in (3, 32, 64, 128):
            program = sparse_program(size)
            width = size+2
            plan = kernel(program, width)
            plan._run((1,)*width, False)
            self.assertIs(plan._pass_readers, False if len(program) < 64 else None)

    def test_sparse_index_is_compact_csr_not_wide_per_variable_masks(self):
        program = sparse_program(1024)
        plan = kernel(program, 1026)
        agenda = plan._calendar(3)
        self.assertIsNotNone(agenda)
        offsets, pcs, _ = plan._pass_readers
        self.assertEqual(len(offsets), plan.width+1)
        self.assertEqual(len(pcs), len(program))
        self.assertEqual(offsets[-1], len(program))
        self.assertIn(pcs.itemsize, (2, 4, 8))

    def test_sparse_start_with_dense_forward_tail_returns_to_scan(self):
        size = 128
        program = tuple(((i,), (), (i+1,)) for i in range(size))
        plan = kernel(program, size+1)
        values = (7,)+(0,)*size
        self.assertEqual(plan._run(values, False), step(program, values)[0])
        self.assertEqual(plan._pass_readers[2], 1)
        self.assertIsNone(plan._calendar(1))
        # The hint chooses work order only. Different quantities on that face
        # and different positive faces still execute their own exact pass.
        values = (2**513+7,)+(0,)*size
        self.assertEqual(plan._run(values, False), step(program, values)[0])
        values = (0, 3)+(0,)*(size-1)
        self.assertEqual(plan._run(values, False), step(program, values)[0])
        values = (1,)*(size+1)
        self.assertEqual(plan._run(values, False), step(program, values)[0])
        values = (7,)+(0,)*size
        self.assertEqual(plan._run(values, False), step(program, values)[0])

    def test_public_finite_delta_checkpoint_and_boundary_zeros(self):
        raw, original = sparse_program(), {v: 0 for v in range(98)}
        original.update({0: 3, 1: 13, 97: 7})
        pool = Pool()
        analysis, program, values, labels = prepared(raw, original, pool)
        expected = literal(program, values, 4)
        self.assertEqual(analysis.apply(values, 10**90), expected)
        expected_zeros = zero_times(program, values)
        for variable in range(analysis.width):
            self.assertEqual(analysis.first_zero(values, variable), expected_zeros[variable])
        self.assertTrue(any(plan._pass_readers for plan in pool._finite_delta.values()))
        build = Path(__file__).resolve().parents[1]/'build'
        build.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=build) as directory:
            path = Path(directory)/'calendar.sqlite'
            save(pool, path)
            restored = load(path)
            number, _ = encode(raw, limits=Limits(max_depth=0))
            other = restored.analyze(number, Limits(max_depth=0))
            self.assertEqual(other.apply(values, 10**90), expected)
            for variable in range(other.width):
                self.assertEqual(other.first_zero(values, variable), expected_zeros[variable])


if __name__ == '__main__':
    unittest.main()
