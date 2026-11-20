"""Exact boundaries, all-coordinate termination and durable return operators."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import random
import tempfile
import unittest
from unittest.mock import patch
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from d0 import Pool
from finite_returns import recognition, Plan, ReturnSpec, records, restore_records
from finite_returns_monomial import Descriptor, _Model, _Cumulant, _merge_profiles
from native_test_paths import BUILD


def literal(rows, values):
    values = list(values)
    for sources, guards, targets in rows:
        if all(values[g] for g in guards):
            q = min(values[s] for s in sources)
            for s in sources:
                values[s] -= q
            for t in targets:
                values[t] += q
    return tuple(values)


def make_plan(rows, n):
    certificate = recognition(rows, n)
    if certificate is None:
        raise AssertionError(('not recognized', rows))
    return Plan(SimpleNamespace(program=rows, width=n, pool=Pool()), certificate)


def return_role_cases():
    tail = (((5,), (), (0,)), ((2,), (), (3, 4)), ((3,), (), (1, 5)),
            ((4,), (), (1,)), ((7,), (), (6,)))
    yield (((0, 1), (6,), (8, 2)),) + tail, 4
    # The first case used to admit a guard certificate that failed on activation.
    for delta in (((0, 1), (6,), (0, 2)), ((0, 1), (0,), (8, 2)),
                  ((0, 1), (6,), (6, 2)), ((0, 0), (6,), (8, 2)),
                  ((0, 1), (6, 6), (8, 2)), ((0, 1), (6,), (2, 2))):
        yield (delta,) + tail, None
    yield (((0, 1), (6,), (8, 2)), ((5,), (), (5,))) + tail[1:], None


def monomial_word(p, q, a, b):
    n, rows = 2, []
    def alloc():
        nonlocal n
        v = n
        n += 1
        return v
    seed_a, seed_b, buffer, delayed, out, late = (alloc() for _ in range(6))
    rows.extend((((delayed,), (), (late,)), ((buffer,), (), (delayed, out))))
    def amplifier(source, target, gain):
        if gain == 1:
            rows.append(((source,), (), (target,)))
        else:
            u, v = alloc(), alloc()
            rows.append(((source,), (), (u, v)))
            amplifier(u, target, gain//2)
            amplifier(v, target, gain-gain//2)
    for seed, target, delay, gain, observe in ((seed_a, 0, p, a, True), (seed_b, 1, q, b, False)):
        stages = [seed]+[alloc() for _ in range(delay-1)]
        for j in range(delay-1, 0, -1):
            rows.append(((stages[j],), (), (target if j == delay-1 else stages[j+1],)))
        actual = seed
        if observe:
            actual = alloc()
            rows.append(((seed,), (), (actual, buffer)))
        amplifier(actual, target if delay == 1 else stages[1], gain)
    return (((0, 1), (), (seed_a, seed_b)),)+tuple(rows), n


def multi_word(k, rotate=0):
    n = 2*k
    def alloc():
        nonlocal n
        v = n
        n += 1
        return v
    x, y, first, last = (alloc() for _ in range(4))
    rows = [((x,), (), (first, last)), ((first,), (), (0,)), ((last,), (), (2*k-2,))]
    for j in range(k-1):
        s, z = alloc(), alloc()
        rows.extend((((2*j, 2*j+1), (), (s, z)), ((s,), (), (2*j+2, 2*j+3)),
                     ((z,), (), (2*j, 2*j+2))))
    rows.extend((((2*k-2, 2*k-1), (), (x, y)), ((y,), (), (1,))))
    rows = tuple(rows)
    rotate %= len(rows)
    return rows[rotate:]+rows[:rotate], n


class FiniteReturns(unittest.TestCase):
    def test_bounded_reader_reuses_a_monomial_without_searching_the_global_date(self):
        from d0_small_power import numeric_budget
        from pid import Limits, encode

        rows, width = monomial_word(17, 19, 1, 2)
        limits = Limits(max_depth=0)
        pid, names = encode(rows, limits=limits, index_to_name=True)
        plan = Pool().analyze(pid, limits)
        stop = names.index(0)
        dense = tuple((7*v+3) % 17 for v in names)
        sparse = tuple(1 << 128 if v == 0 else int(v == 1) for v in names)
        plan.apply(dense, 2)
        # A later zero in the sparse entry lies outside the bounded query.
        # After falling back, the original reader still proves NEVER again.
        with numeric_budget(4096), patch.object(_Cumulant, 'compile',
                                               side_effect=AssertionError('unbounded search')):
            a = plan.first_zero_until(dense, 257, stop)
            self.assertEqual((a.status, a.certificate), ('NEVER', 'specialized-prefix'))
            b = plan.first_zero_until(sparse, 257, stop)
            self.assertEqual((b.status, b.steps), ('UP_TO', 257))
            self.assertEqual(plan.first_zero_until(dense, 257, stop).status, 'NEVER')

    def test_monomial_date_does_not_use_the_state_quota_for_comparisons(self):
        from d0_small_power import numeric_budget

        rows, width = monomial_word(3, 5, 2, 3)
        descriptor = Descriptor(recognition(rows, width))
        initial = (1 << 4100, 1)+(0,)*(width-2)
        with numeric_budget(4110):
            self.assertEqual(descriptor.first_zero(initial, 0), 12941)
        with numeric_budget(4100):
            with self.assertRaisesRegex(RuntimeError, 'limite numerico'):
                descriptor.first_zero(initial, 0)
            with self.assertRaisesRegex(RuntimeError, 'limite numerico'):
                descriptor.apply(initial, 0)

    def test_monomial_date_skips_late_residues(self):
        rows, n = monomial_word(17, 19, 1, 2)
        descriptor = Descriptor(ReturnSpec(2, n, rows, (0, (0, 1), 17, 19, 1, 2)))
        # A large value in the output sink forces the symbolic date path.
        initial = (16, 1, 0, 0, 0, 0, 1 << 4097)+(0,)*(n-7)
        current = initial
        for _ in range(77):
            self.assertGreater(current[0], 0)
            current = literal(rows, current)
        self.assertEqual(current[0], 0)
        compiled = []
        compile_phase = _Cumulant.compile

        def observe(cumulative, phase):
            compiled.append(phase)
            return compile_phase(cumulative, phase)

        with patch.object(_Cumulant, 'compile', observe):
            self.assertEqual(descriptor.first_zero(initial, 0), 77)
        self.assertGreater(len(compiled), 0)
        self.assertLess(len(compiled), 17*19)


    def test_sparse_monomial_readers_preserve_the_dense_snapshot(self):
        from finite_returns import _eye, _fixed, _matrix, _mm, _mv

        rows, width = monomial_word(12, 17, 1, 2)
        rows = rows[3:]+rows[:3]
        certificate = recognition(rows, width)
        self.assertEqual(certificate.kind, 2)
        descriptor = Descriptor(certificate)
        pc = certificate.data[0]
        background = _matrix(rows[pc+1:], width)
        ordinary = _matrix(rows[pc+1:]+rows[:pc], width)
        depth, projection = _fixed(ordinary)
        impulse = tuple(int(v in rows[pc][2])-int(v in rows[pc][0]) for v in range(width))
        packet = _mv(ordinary, impulse)
        steady = _mv(projection, packet)
        readers = [list(steady)]+[[0]*width for _ in range(depth)]
        power = _eye(width)
        for age in range(depth):
            for v, (current, final) in enumerate(zip(_mv(power, packet), steady)):
                readers[age][v] += current-final
                readers[age+1][v] -= current-final
            power = _mm(ordinary, power)
        initial = _mv(background, impulse)
        rotated = [_mv(background, row) for row in readers]
        wire = (initial, tuple(a-b for a,b in zip(rotated[0], initial)), *rotated[1:])
        self.assertEqual((descriptor.H, descriptor.P, descriptor.W, descriptor.Bmat),
                         (depth, projection, wire, background))

    def check_plan(self, plan, initial, horizon=96):
        x, states = initial, [initial]
        first = [0 if not v else None for v in x]
        for t in range(1, horizon+1):
            x = literal(plan.word.program, x)
            states.append(x)
            for i, v in enumerate(x):
                if not v and first[i] is None:
                    first[i] = t
        for t in (0, 1, 2, 7, horizon):
            self.assertEqual(plan._apply(initial, t), states[t])
        for i, expected in enumerate(first):
            actual = plan._first_zero(initial, i)
            if expected is None:
                self.assertTrue(actual is None or actual > horizon)
            else:
                self.assertEqual(actual, expected)

    def test_monomial_rotated_all_readers(self):
        rng = random.Random(7832)
        for case in range(70):
            p, q, a, b = (rng.randrange(1, 5) for _ in range(4))
            rows, n = monomial_word(p, q, a, b)
            rotation = rng.randrange(len(rows))
            rows = rows[rotation:]+rows[:rotation]
            plan = make_plan(rows, n)
            initial = tuple(rng.randrange(12) for _ in range(n))
            self.check_plan(plan, initial)

    def test_private_multiple_original_cuts(self):
        rng = random.Random(994)
        for case in range(55):
            rows, n = multi_word(rng.randrange(1, 4), rng.randrange(100))
            plan = make_plan(rows, n)
            self.assertEqual(plan.spec.kind, 1)
            self.check_plan(plan, tuple(rng.randrange(12) for _ in range(n)))

    def test_external_prefix_uses_pc_wraps(self):
        for length in (1, 3, 11):
            chain = tuple(((i,), (), ((i+1,) if i < length+1 else (0,)))
                          for i in range(2, length+2))
            delta = ((0, 1), (), (2,))
            for rows, expected_h in (((delta,)+chain, 2),
                                     (chain+(delta,), 1),
                                     ((delta,)+chain[::-1], length+1)):
                plan = make_plan(rows, length+2)
                self.assertEqual(plan.spec.kind, 1)
                self.assertEqual(plan.spec.data[2], expected_h)
                self.check_plan(plan, tuple(range(1, length+3)), 70)

    def test_passive_guards_and_cycles(self):
        rows, n = multi_word(2, 3)
        # Observe private banks without modifying their return ancestors.
        rows += (((n,), (0, 2), (n+1,)), ((n+1,), (1,), (n,)))
        n += 2
        self.check_plan(make_plan(rows, n), (4, 17, 2, 19)+(0,)*(n-6)+(1, 2), 180)

    def test_merge_profiles_preserves_gaps_crossings_and_first_match(self):
        fixed = (0, 0, 0, 10, 1)
        slope = (0, 0, 2, 0, 1)
        cases = (
            (((0, 2, fixed), (5, 7, fixed)), ()),
            (((0, 10, fixed),), ((1, 9, slope), (10, None, fixed))),
            (((8, 10, slope), (0, 3, fixed), (2, 10, slope), (4, 4, slope)),
             ((6, None, fixed), (0, 9, slope))),
            (((0, None, fixed),), ((0, 4, slope), (8, 10, slope))),
        )

        def active(pieces, point):
            return next((curve for lo, hi, curve in pieces
                         if lo <= point and (hi is None or point < hi)), None)

        for left, right in cases:
            with self.subTest(left=left, right=right):
                result = _merge_profiles(left, right, 1, 1)
                for point in range(20):
                    available = [curve for curve in (active(left, point), active(right, point))
                                 if curve is not None]
                    expected = min(available, key=lambda c: c[2]*point+c[3]) if available else None
                    self.assertEqual(active(result, point), expected)
        self.assertEqual(_merge_profiles(cases[0][0], (), 1, 1), cases[0][0])

    def test_monomial_envelope_keeps_the_minimum_after_integer_ties(self):
        exponential = (0, 1, 0, 0, 1)
        cases = (
            (1, 2, exponential, (0, 0, 0, 4, 1)),  # 2**m = 4 at m=2.
            (1, 2, exponential, (0, 0, 2, 0, 1)),  # 2**m = 2*m at m=1,2.
            (2, 3, (3, 0, 0, 0, 1), (0, 1, 0, 3, 1)),  # 3*2**m = 3**m+3 at m=1,2.
        )
        for r, z, a, b in cases:
            for lo, hi in ((0, 10), (1, 10), (0, 3)):
                for left, right in ((a, b), (b, a)):
                    with self.subTest(r=r, z=z, lo=lo, hi=hi, left=left, right=right):
                        profile = _merge_profiles(((lo, hi, left),), ((lo, hi, right),), r, z)
                        for m in range(lo, hi):
                            expected = min((left, right),
                                           key=lambda c: c[0]*r**m+c[1]*z**m+c[2]*m+c[3])
                            got = next(c for start, end, c in profile if start <= m < end)
                            self.assertEqual(got, expected, f"m={m}")

    def test_terminal_guards(self):
        rows = (((0, 1), (), (2, 3)), ((2,), (), (0, 4)),
                ((3,), (4,), (1,)), ((5,), (), (4,)))
        plan = make_plan(rows, 6)
        self.assertEqual(plan.spec.kind, 4)
        for values in ((3, 19, 0, 0, 0, 1), (3, 19, 0, 0, 0, 0), (0, 7, 0, 2, 0, 0)):
            self.check_plan(plan, values)
        self.assertTrue(plan.guard_events)

    def test_direct_return_recognition_requires_disjoint_roles(self):
        from pid import encode, Limits

        for rows, kind in return_role_cases():
            with self.subTest(rows=rows):
                if kind is None:
                    with self.assertRaisesRegex(ValueError, 'disjoint and unique'):
                        encode(rows, limits=Limits(max_depth=0))
                    self.assertIsNone(recognition(rows, 9))
                else:
                    encode(rows, limits=Limits(max_depth=0))
                    plan = make_plan(rows, 9)
                    self.assertEqual(plan.spec.kind, kind)
                    self.check_plan(plan, (5, 18, 0, 0, 0, 0, 0, 1, 0))

    def test_direct_return_recognition_requires_valid_shape_and_indices(self):
        rows, kind = next(return_role_cases())
        for invalid, width in (((), 9), (((0, 1), (6,)), 9),
                               (((0, 1), (6,), (8, 2), ()), 9),
                               (((), (6,), (8, 2)), 9),
                               (((0, 1, 9), (6,), (8, 2)), 10),
                               (((0, 1), (6, 9, 10), (8, 2)), 11),
                               (((0, 1), (6,), (8, 2, 9)), 10),
                               (((0, 1), (-1,), (8, 2)), 9),
                               (((0, 1), (9,), (8, 2)), 9),
                               (((0, 1), (6,), (9, 2)), 9),
                               (((0, 1), (6.0,), (8, 2)), 9),
                               (((0, 1), (True,), (8, 2)), 9)):
            with self.subTest(invalid=invalid, width=width):
                self.assertIsNone(recognition((invalid,) + rows[1:], width))
                self.assertIsNone(recognition(rows + (invalid,), width))
        self.assertIsNone(recognition(rows, 8))
        self.assertEqual(recognition([list(map(list, row)) for row in rows], 9).kind, kind)

    def test_euclidean_quadratic_observer(self):
        rows = (((0, 1), (), (2, 3)), ((0,), (), (1,)), ((2,), (), (0,)))
        plan = make_plan(rows, 4)
        self.assertEqual(plan.spec.kind, 3)
        rng = random.Random(191)
        for _ in range(35):
            self.check_plan(plan, tuple(rng.randrange(30) for _ in range(4)), 180)
        large, t = (1 << 4096)+12345, (1 << 2000)+1001
        self.assertEqual(plan._apply((7, large, 0, 11), t), (7, large-7*t, 0, 11+7*t))
        self.assertIsNone(plan._first_zero((7, large, 0, 11), 3))

    def test_astronomical_first_zero_without_huge_observer(self):
        rows = (((6,), (), (0, 1)), ((7,), (), (2, 3)), ((8,), (), (10, 11)),
                ((10,), (), (4, 5)), ((11,), (), (4, 5)), ((2, 3), (), (7, 9)),
                ((9,), (), (0, 12)), ((0, 1), (), (6, 12)), ((4, 5), (), (8, 12)))
        plan = make_plan(rows, 13)
        gap, expanding = (1 << 2048)+117, (1 << 4096)+1
        self.assertEqual(plan._first_zero((0, gap, 1, 1, expanding, expanding)+(0,)*7, 1), gap)

    def test_unit_gain_huge_skew_and_horizon(self):
        rows, n = monomial_word(3, 5, 1, 2)
        plan = make_plan(rows, n)
        values = (1 << 4096, 1)+(0,)*(n-2)
        horizon = (1 << 2000)+117
        answer = plan._apply(values, horizon)
        self.assertTrue(all(v >= 0 for v in answer))
        for i in range(n):
            zero = plan._first_zero(values, i)
            if zero is not None:
                self.assertEqual(plan._apply(values, zero)[i], 0)

    def test_positive_flow_proof_and_zero_window_fallback(self):
        rows, n = monomial_word(17, 19, 1, 2)
        descriptor = Descriptor(ReturnSpec(2, n, rows, (0, (0, 1), 17, 19, 1, 2)))
        dense = tuple((7*i+3) % 17 for i in range(n))
        # Verify that this case actually uses the proof, rather than merely
        # agreeing with the expensive evaluator it is intended to avoid.
        with patch.object(_Cumulant, 'compile', side_effect=AssertionError('unexpected envelope')):
            self.assertIsNone(descriptor.first_zero(dense, 0))
            self.assertEqual(descriptor.first_zero((1 << 128, 1)+(0,)*(n-2), 0), 2433)
        with patch.object(_Cumulant, 'compile', side_effect=ArithmeticError('exact fallback')):
            with self.assertRaisesRegex(ArithmeticError, 'exact fallback'):
                descriptor.first_zero((1 << 4097, 1)+(0,)*(n-2), 0)
        rng = random.Random(319177)
        for case in range(110):
            p, q, a, b = (rng.randrange(1, 6) for _ in range(4))
            rows, n = monomial_word(p, q, a, b)
            cut = rng.randrange(len(rows))
            rows = rows[cut:]+rows[:cut]
            pc = next(j for j, row in enumerate(rows) if len(row[0]) == 2)
            descriptor = Descriptor(ReturnSpec(2, n, rows, (pc, rows[pc][0], p, q, a, b)))
            values = tuple(rng.randrange(1, 20) if case % 2 else rng.randrange(2) for _ in range(n))
            mask = descriptor._positive_mask
            descriptor._positive_mask = 0
            expected = tuple(descriptor.first_zero(values, i) for i in (0, 1, 2, n-1))
            descriptor._positive_mask = mask
            self.assertEqual(tuple(descriptor.first_zero(values, i) for i in (0, 1, 2, n-1)), expected)
        # Coprimality is unnecessary. A zero in the lag window prevents a
        # positive-flow certificate, and this short period uses the envelope.
        rows, n = monomial_word(4, 6, 1, 2)
        descriptor = Descriptor(ReturnSpec(2, n, rows, (0, (0, 1), 4, 6, 1, 2)))
        values = (1 << 128, 1)+(0,)*(n-2)
        with patch.object(_Cumulant, 'compile', side_effect=ArithmeticError('exact fallback')):
            with self.assertRaisesRegex(ArithmeticError, 'exact fallback'):
                descriptor.first_zero(values, 0)
        first = descriptor.first_zero(values, 0)
        self.assertEqual(first, 769)
        current = values
        for _ in range(first-1):
            self.assertGreater(current[0], 0)
            current = literal(rows, current)
        self.assertGreater(current[0], 0)
        self.assertEqual(literal(rows, current)[0], 0)

    def test_integer_affine_semigroup_against_dynamic_program(self):
        rng = random.Random(186)
        for _ in range(150):
            p, q = rng.randrange(1, 8), rng.randrange(1, 8)
            a, b = rng.randrange(1, 8), rng.randrange(1, 8)
            model = _Model(p, q, a, b, rng.randrange(1, 50), rng.randrange(1, 50))
            x = rng.randrange(1, 100)
            values = [x]
            for t in range(1, 120):
                candidates = []
                if t >= model.p and values[t-model.p] is not None:
                    candidates.append(model.A+model.a*values[t-model.p])
                if t >= model.q and values[t-model.q] is not None:
                    candidates.append(model.B+model.b*values[t-model.q])
                values.append(min(candidates) if candidates else None)
                self.assertEqual(model.cost(t, x), values[-1])

    def test_shared_snapshot_roundtrip(self):
        rows, n = multi_word(3, 7)
        plan = make_plan(rows, n)
        rng = random.Random(77)
        for _ in range(10):
            self.check_plan(plan, tuple(rng.randrange(10) for _ in range(n)))
        operators = {op: i for i, op in enumerate(plan.word.pool._resource_ops.values())}
        saved = defaultdict(dict)
        for slot, key, value in records(plan, operators):
            saved[slot][key] = value
        restored = Plan(plan.word, plan.spec)
        restore_records(restored, saved, {i: op for op, i in operators.items()})
        again = defaultdict(dict)
        for slot, key, value in records(restored, operators):
            again[slot][key] = value
        self.assertEqual(saved, again)

    def test_sqlite_retains_return_information(self):
        from components import intern_word
        pool = Pool()
        rows, n = monomial_word(3, 5, 1, 2)
        examples = [(rows, n), multi_word(3, 4),
            ((((0, 1), (), (2, 3)), ((2,), (), (0, 4)),
              ((3,), (4,), (1,)), ((5,), (), (4,))), 6)]
        # A terminal guard can become true, whereas a readonly false guard
        # selects an ordinary face with an unused original coordinate.
        examples += [(((rows[0][0], (7,), rows[0][2]),)+rows[1:], n),
                     (((rows[0][0], (n,), rows[0][2]),)+rows[1:], n+1)]
        words, answers = [], []
        for rows, n in examples:
            word = intern_word(pool, 6, n, rows)
            self.assertTrue(word.supported)
            solver = word.solver()
            values = tuple((i*7+3) % 13 for i in range(n))
            if rows[0][1]:
                values = list(values)
                values[rows[0][1][0]] = 0
                values = tuple(values)
            answer = solver._apply(values, 137), tuple(solver._first_zero(values, i) for i in range(n))
            words.append((rows, n, values))
            answers.append(answer)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'returns.sqlite3'
            pool.save(path)
            loaded = Pool(path)
            for (rows, n, values), answer in zip(words, answers):
                word = next(w for w in loaded._words.values() if w.program == rows and w.width == n)
                solver = word.solver()
                self.assertEqual((solver._apply(values, 137),
                                  tuple(solver._first_zero(values, i) for i in range(n))), answer)
            saved = loaded.save(path)
            self.assertEqual(saved['written_entries'], 0)

    def test_incremental_return_graph_ownership(self):
        from contextlib import closing
        from sqlite3 import connect
        from components import intern_word
        from d0_journal import Journal
        from d0_sqlite import checkpoint

        pool = Pool()
        pool._journal = Journal(True)
        rows, n = multi_word(2, 3)
        guarded = rows+(((n,), (0, 2), (n+1,)), ((n+1,), (1,), (n,)))
        horizon = 256
        cases = []
        for program, width in ((rows, n), (guarded, n+2)):
            word = intern_word(pool, 6, width, program)
            self.assertEqual(word._strategy, 'return')
            initial = tuple((i*7+3) % 17 for i in range(width))
            state, first = initial, None
            for step in range(horizon+1):
                if first is None and not state[1]:
                    first = step
                if step < horizon:
                    state = literal(program, state)
            cases.append((word, initial, state, first))

        def check(word, initial, state, first):
            solver = word.solver()
            self.assertEqual(solver._apply(initial, horizon), state)
            date = solver._first_zero(initial, 1)
            self.assertEqual(date if date is not None and date <= horizon else None, first)

        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as directory:
            path = Path(directory)/'returns.sqlite3'
            for case in cases:
                check(*case)
            self.assertFalse(any(kind == 2 and owner.identity < 0
                                 for kind, owner in pool._journal.facts))
            cold = checkpoint(pool, path)
            self.assertFalse(cold['fallback'])
            self.assertGreater(cold['written_entries'], 0)
            for case in cases:
                check(*case)
            warm = checkpoint(pool, path)
            self.assertFalse(warm['fallback'])
            self.assertEqual(warm['facts_visited'], 0)
            self.assertEqual(warm['written_bytes'], 0)

            loaded = Pool(path)
            for word, initial, state, first in cases:
                restored = next(w for w in loaded._words.values() if w.program == word.program
                                and w.width == word.width)
                check(restored, initial, state, first)
            with closing(connect(path)) as db:
                slots = {slot for slot, in db.execute('SELECT DISTINCT slot FROM d0_entries')}
            self.assertTrue({122, 124, 129} <= slots)
            full = pool.save(path)
            self.assertEqual(full['inserted_objects'], 0)
            self.assertEqual(full['written_entries'], 0)

    def stale_return_writers(self, journal_mode, first):
        from contextlib import closing
        from sqlite3 import connect
        from d0_journal import Journal
        from d0_sqlite import checkpoint
        from finite_returns import _Mode
        from test_hierarchy import fixture

        rows, n = multi_word(2, 3)
        rows += (((n,), (0, 2), (n+1,)), ((n+1,), (1,), (n,)))
        pid, program, values, names = fixture(rows, [11 if v == 4 else 0 for v in range(n+2)])
        build = Path(__file__).resolve().parents[1]/'build'
        build.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=build, prefix='stale return ')
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name)/'returns.sqlite3'

        seed = Pool()
        seed.analyze(pid).parts[0].word.solver()
        seed.save(path)
        with closing(connect(path)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode='+journal_mode).fetchone(), (journal_mode,))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM d0_entries WHERE slot=124').fetchone(), (0,))

        signs = (0, 0)
        early, late = (Pool().load(path, programs=[pid]) for _ in range(2))
        for pool, masks in ((early, first), (late, (*reversed(first), 66))):
            pool._journal = Journal(True)
            plan = pool.analyze(pid).parts[0].word.solver()
            mode = plan.modes[signs] = _Mode(plan, signs)
            for mask in masks:
                mode.support._populate(mask)

        # 64→17→19 can be stored as one segment or two. The stale writer also
        # knows 66→17, so its update has to join a path in the committed graph.
        original = (64,) if first[0] == 17 else (64, 17)
        self.assertFalse(checkpoint(early, path)['fallback'])
        merged = checkpoint(late, path)
        self.assertFalse(merged['fallback'])
        self.assertEqual(merged['written_entries'], 3)
        self.assertEqual(late.save(path)['written_entries'], 0)
        restored = Pool().load(path, programs=[pid]).analyze(pid)
        support = restored.parts[0].word.solver().modes[signs].support
        self.assertEqual(set(support.nodes), {17, 19, 64, 66})
        self.assertEqual(support.nodes[64].segment, original)
        self.assertIs(support.nodes[66].join, support.nodes[17])
        self.assertEqual(tuple(support.trajectory(66).states), (66, 17, 19))
        return path, pid, program, values, names.index(4), restored

    def test_stale_return_graph_writers(self):
        from test_hierarchy import literal_hierarchy

        for journal_mode in ('delete', 'wal'):
            for first in ((17, 64), (64, 17)):
                with self.subTest(journal_mode=journal_mode, first=first):
                    _, _, program, values, stop, restored = self.stale_return_writers(journal_mode, first)
                    for variable in (None, stop):
                        expected = literal_hierarchy(program, values, 128, variable)
                        result = restored.evaluate(values, 128, stop_variable=variable)
                        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated), expected)

    def test_stale_return_graph_reopens_in_gmp(self):
        from test_d0_sqlite import Native
        from test_hierarchy import literal_hierarchy, native_query

        with Native() as native:
            path, pid, program, values, stop, _ = self.stale_return_writers('wal', (17, 64))
            self.assertEqual(native.request(f'loadselectedlearned 1 {pid} - - - - {path}')['loaded'], 1)
            identifier = native.request(f'analyze {pid} - - - -')['id']
            state = native_query(native, 'applyl0', identifier, values, 128)
            self.assertEqual(tuple(state['values']), literal_hierarchy(program, values, 128)[0])
            expected = literal_hierarchy(program, values, 128, stop)
            result = native_query(native, 'evaluatel0', identifier, values, 128, stop)
            self.assertEqual((tuple(result['values']), result['steps'], result['first_zero'], result['terminated']),
                             expected)
            exported = path.with_name('exported.sqlite3')
            self.assertTrue(native.request(f'save {exported}')['saved'])
        result = Pool().load(exported, programs=[pid]).analyze(pid).evaluate(values, 128, stop_variable=stop)
        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated), expected)

    def python_return_database(self, journal_mode, masks):
        from contextlib import closing
        from sqlite3 import connect
        from finite_returns import _Mode
        from pid import Call
        from test_hierarchy import fixture

        rows, n = multi_word(2, 3)
        rows += (((n,), (0, 2), (n+1,)), ((n+1,), (1,), (n,)))
        child, _, _, _ = fixture(rows, [0]*(n+2))
        timer = n+2
        parent, program, values, names = fixture((Call(((timer,), (), (timer+1,)), rows),),
                                                  [0]*n+[11, 0, 128, 0])
        build = Path(__file__).resolve().parents[1]/'build'
        build.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=build, prefix='python return ')
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name)/'returns.sqlite3'

        pool = Pool()
        plan = pool.analyze(child).parts[0].word.solver()
        plan.modes[(0, 0)] = mode = _Mode(plan, (0, 0))
        for mask in masks:
            mode.support._populate(mask)
        pool.analyze(parent).child(0, 0)
        pool.save(path)
        with closing(connect(path)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode='+journal_mode).fetchone(), (journal_mode,))
        return path, child, parent, program, values, names.index(timer)

    @staticmethod
    def return_topology(path):
        from contextlib import closing
        from sqlite3 import connect

        with closing(connect(path)) as db:
            rows = db.execute('SELECT owner,slot,key,value FROM d0_entries WHERE slot IN (123,124)')
            return {(owner, slot, key): value for owner, slot, key, value in rows}

    def test_gmp_full_save_preserves_python_return_segments(self):
        from test_d0_sqlite import Native

        with Native() as native:
            path, child, _, _, _, _ = self.python_return_database('delete', (17, 64))
            original = self.return_topology(path)
            self.assertEqual(native.request(f'loadselectedlearned 1 {child} - - - - {path}')['loaded'], 1)
            self.assertTrue(native.request(f'save {path}')['saved'])
            self.assertEqual(self.return_topology(path), original)

    def test_gmp_save_attaches_new_prefix_to_python_return_segment(self):
        from test_d0_sqlite import Native

        with Native() as native:
            target, child, _, _, _, _ = self.python_return_database('wal', (17, 64))
            source, _, _, _, _, _ = self.python_return_database('wal', (64, 17, 66))
            original = self.return_topology(target)
            self.assertEqual(native.request(f'loadselectedlearned 1 {child} - - - - {source}')['loaded'], 1)
            self.assertTrue(native.request(f'save {target}')['saved'])
            updated = self.return_topology(target)
            self.assertEqual({key: updated[key] for key in original}, original)
            self.assertEqual(sorted(slot for _, slot, _ in updated.keys()-original.keys()), [123, 124])
            self.assertTrue(native.request(f'save {target}')['saved'])
            self.assertEqual(self.return_topology(target), updated)
        restored = Pool().load(target, programs=[child]).analyze(child)
        support = restored.parts[0].word.solver().modes[(0, 0)].support
        self.assertIs(support.nodes[66].join, support.nodes[17])
        self.assertEqual(tuple(support.trajectory(66).states), (66, 17, 19))

    def test_gmp_save_rejects_changed_return_successor(self):
        from contextlib import closing
        from sqlite3 import connect
        from d0_binary import tree_pack, tree_unpack
        from test_d0_sqlite import Native
        from test_hierarchy import native_query

        with Native() as native:
            path, _, parent, _, values, _ = self.python_return_database('wal', (17, 64))
            self.assertEqual(native.request(f'loadselectedlearned 1 {parent} - - - - {path}')['loaded'], 1)
            identifier = native.request(f'analyze {parent} - - - -')['id']
            native_query(native, 'applyl0', identifier, values, 1)
            with closing(connect(path)) as db:
                key = tree_pack(((), (0, 0), 64))
                owner, value = db.execute('SELECT owner,value FROM d0_entries WHERE slot=124 AND key=?',
                                          (key,)).fetchone()
                successor, *node = tree_unpack(value)
                self.assertEqual(successor, 17)
                db.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=124 AND key=?',
                           (tree_pack((19, *node)), owner, key))
                db.commit()
                before = list(db.execute('SELECT * FROM d0_entries')), list(db.execute('SELECT * FROM d0_objects'))
                failed = native.request(f'save {path}', allow_error=True)
                self.assertIn('conflicting return graph node', failed['error'])
                after = list(db.execute('SELECT * FROM d0_entries')), list(db.execute('SELECT * FROM d0_objects'))
                self.assertEqual(after, before)

    def test_gmp_checkpoint_extends_python_return_segments(self):
        from test_d0_sqlite import Native
        from test_hierarchy import literal_hierarchy, native_query
        from test_repl import native_command, run_console, transcript

        command = native_command()
        for journal_mode in ('delete', 'wal'):
            for masks in ((17, 64), (64, 17)):
                with self.subTest(journal_mode=journal_mode, masks=masks):
                    path, child, parent, program, values, stop = self.python_return_database(journal_mode, masks)
                    original = self.return_topology(path)
                    self.assertEqual(sum(slot == 123 for _, slot, _ in original), 2 if masks[0] == 17 else 1)
                    state = literal_hierarchy(program, values, 1)[0]
                    line = ' '.join(map(str, values))
                    result = run_console(command, f'{parent}\n{line}\n\n\n', db=path)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stderr, '')
                    self.assertEqual(transcript(result.stdout)[1][1][0], ' '.join(map(str, state)))
                    updated = self.return_topology(path)
                    self.assertEqual({key: updated[key] for key in original}, original)
                    self.assertEqual([slot for _, slot, _ in updated.keys()-original.keys()], [124])

                    restored = Pool().load(path, programs=[child, parent])
                    support = restored.analyze(child).parts[0].word.solver().modes[(0, 0)].support
                    self.assertEqual(set(support.nodes), {17, 19, 64, 1024})
                    self.assertEqual(tuple(support.trajectory(64).states), (64, 17, 19))
                    self.assertEqual(tuple(support.trajectory(1024).states), (1024,))
                    parent_analysis = restored.analyze(parent)
                    self.assertEqual(parent_analysis.apply(values, 1), state)
                    expected = literal_hierarchy(program, values, 4, stop)
                    self.assertEqual(expected[2], 1)
                    evaluated = parent_analysis.evaluate(values, 4, stop_variable=stop)
                    self.assertEqual((evaluated.values, evaluated.steps, evaluated.first_zero,
                                      evaluated.terminated), expected)
                    with Native() as native:
                        self.assertEqual(native.request(f'loadselectedlearned 1 {parent} - - - - {path}')['loaded'], 1)
                        identifier = native.request(f'analyze {parent} - - - -')['id']
                        self.assertEqual(tuple(native_query(native, 'applyl0', identifier, values, 1)['values']), state)
                        evaluated = native_query(native, 'evaluatel0', identifier, values, 4, stop)
                        self.assertEqual((tuple(evaluated['values']), evaluated['steps'], evaluated['first_zero'],
                                          evaluated['terminated']), expected)
                        self.assertTrue(native.request(f'save {path}')['saved'])
                    self.assertEqual(self.return_topology(path), updated)

    def test_gmp_checkpoint_attaches_prefix_learned_from_new_input(self):
        for journal_mode in ('delete', 'wal'):
            with self.subTest(journal_mode=journal_mode):
                self._check_gmp_return_prefix_checkpoint(journal_mode, stale=False)

    def test_gmp_checkpoint_reuses_prefix_committed_after_load(self):
        for journal_mode in ('delete', 'wal'):
            with self.subTest(journal_mode=journal_mode):
                self._check_gmp_return_prefix_checkpoint(journal_mode, stale=True)

    def _check_gmp_return_prefix_checkpoint(self, journal_mode, *, stale):
        from contextlib import closing
        from re import escape
        from sqlite3 import connect
        from d0_binary import tree_pack, tree_unpack
        from pid import Call
        from test_console_checkpoint import console_process, read_until
        from test_d0_sqlite import BUILD, Native
        from test_hierarchy import fixture, literal_hierarchy, native_query
        from test_repl import METRIC, native_command, run_console, transcript

        command = native_command()
        rows, n = multi_word(2, 3)
        rows += (((n,), (0, 2), (n+1,)), ((n+1,), (1,), (n,)))
        rows += tuple(((i,), (n,), (i+1,)) for i in range(n+5, n+1, -1))
        width = n+7
        child, child_program, _, child_names = fixture(rows, [0]*width)
        parent, program, values, names = fixture(
            (Call(((width,), (), (width+1,)), rows),),
            [11 if i in (n, n+2) else 0 for i in range(width)]+[128, 0])
        def child_input(position):
            return tuple(11 if i in (n, position) else 0 for i in child_names)

        stop = names.index(width)
        expected = literal_hierarchy(program, values, 4, stop)
        self.assertEqual(expected[2], 1)
        line = ' '.join(map(str, values))
        output = ' '.join(map(str, expected[0]))
        key = tree_pack(((), (0, 0), 17408))

        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as directory:
            path = Path(directory)/'returns.sqlite3'
            seed = Pool()
            seed.analyze(child).apply(child_input(n+4 if stale else n+3), 128)
            seed.analyze(parent).child(0, 0)
            seed.save(path)
            with closing(connect(path)) as db:
                self.assertEqual(db.execute('PRAGMA journal_mode='+journal_mode).fetchone(), (journal_mode,))
            original = self.return_topology(path)
            owner, = {owner for owner, _, _ in original}

            if stale:
                with console_process(command, path) as (process, stdout, stderr):
                    process.stdin.write(f'{parent}\n')
                    process.stdin.flush()
                    read_until(stdout, rf'^0> {METRIC.pattern}$')
                    self.assertEqual(self.return_topology(path), original)

                    writer = Pool().load(path, programs=[child, parent])
                    writer.analyze(child).apply(child_input(n+3), 128)
                    writer.save(path)
                    committed = self.return_topology(path)
                    suffix = tree_pack(((), (0, 0), 5120))
                    self.assertEqual({k: committed[k] for k in original}, original)
                    self.assertEqual(committed.keys()-original.keys(), {(owner, 123, suffix), (owner, 124, suffix)})

                    process.stdin.write(f'{line}\n')
                    process.stdin.flush()
                    read_until(stdout, rf'^\d+> {escape(output)}$')
                    self.assertIn((owner, 123, key), self.return_topology(path))
                    process.stdin.write('\n\n')
                    process.stdin.close()
                    self.assertEqual(process.wait(timeout=15), 0, list(stderr.queue))
                self.assertEqual(list(stderr.queue), [None])
            else:
                committed = original
                result = run_console(command, f'{parent}\n{line}\n\n\n', db=path)
                self.assertEqual((result.returncode, result.stderr), (0, ''), result.stdout)
                self.assertEqual(transcript(result.stdout)[1][1][0], output)

            updated = self.return_topology(path)
            self.assertEqual({k: updated[k] for k in committed}, committed)
            self.assertEqual(updated.keys()-committed.keys(), {(owner, 123, key), (owner, 124, key)})
            self.assertEqual(tree_unpack(updated[owner, 123, key]), ((17408,), 5120))

            restored = Pool().load(path, programs=[child, parent])
            child_analysis = restored.analyze(child)
            support = child_analysis.parts[0].word.solver().modes[(0, 0)].support
            self.assertIs(support.nodes[17408].join, support.nodes[5120])
            self.assertEqual(tuple(support.trajectory(17408).states), (17408, 5120, 9216))
            evaluated = restored.analyze(parent).evaluate(values, 4, stop_variable=stop)
            self.assertEqual((evaluated.values, evaluated.steps, evaluated.first_zero, evaluated.terminated),
                             expected)
            with Native() as native:
                self.assertEqual(native.request(f'loadselectedlearned 1 {parent} - - - - {path}')['loaded'], 1)
                identifier = native.request(f'analyze {parent} - - - -')['id']
                evaluated = native_query(native, 'evaluatel0', identifier, values, 4, stop)
                self.assertEqual((tuple(evaluated['values']), evaluated['steps'],
                                  evaluated['first_zero'], evaluated['terminated']), expected)

                identifier = native.request(f'analyze {child} - - - -')['id']
                inputs = child_input(n+2)
                answers = [literal_hierarchy(child_program, inputs, 128, variable)
                           for variable in range(len(inputs))]
                self.assertEqual(answers[child_names.index(n+2)][2], 1)
                for variable, expected_child in enumerate(answers):
                    evaluated = child_analysis.evaluate(inputs, 128, stop_variable=variable)
                    self.assertEqual((evaluated.values, evaluated.steps, evaluated.first_zero,
                                      evaluated.terminated), expected_child)
                    evaluated = native_query(native, 'evaluatel0', identifier, inputs, 128, variable)
                    self.assertEqual((tuple(evaluated['values']), evaluated['steps'], evaluated['first_zero'],
                                      evaluated['terminated']), expected_child)
                self.assertTrue(native.request(f'save {path}')['saved'])
            self.assertEqual(self.return_topology(path), updated)
            with closing(connect(path)) as db:
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone(), ('ok',))


if __name__ == '__main__':
    unittest.main()
