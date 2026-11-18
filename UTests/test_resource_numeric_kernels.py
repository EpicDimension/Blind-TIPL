"""Independent numerical witnesses for finite-resource optimizations."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import random
from pathlib import Path
import tempfile
import unittest

from d0 import Pool
from resources import (get_operator, _consumption, _crossing, _lift_crossing, _Functional)


def literal(matrix, debits, values, count, cap=None):
    accumulated = [0]*len(debits)
    for _ in range(count):
        for i, row in enumerate(debits):
            accumulated[i] += sum(c*v for c, v in zip(row, values))
            if cap is not None:
                accumulated[i] = min(cap, accumulated[i])
        values = tuple(sum(c*v for c, v in zip(row, values)) for row in matrix)
        if cap is not None:
            values = tuple(min(v, cap) for v in values)
    return values, tuple(accumulated)


def macro_word(guarded=False):
    return (((0, 3), (), (4,)), ((4,), (3,) if guarded else (), (0,)),
            ((0,), (), (5,)), ((1,), (), (0,)), ((5,), (), (1,)),
            ((2,), (), (0, 6)), ((6,), (), (2,)))


def macro_state(count, fuel, labels, a=2, b=3, c=5):
    k, tail = divmod(count, 2)
    debit = k*(a+b)+c*k*k+tail*(a+k*c)
    result = {0: b+(k+1)*c if tail else a+k*c,
              1: a+k*c if tail else b+k*c,
              2: c, 3: max(0, fuel-debit), 4: 0, 5: 0, 6: 0}
    return tuple(result[v] for v in sorted(labels, key=labels.get))


class NumericResources(unittest.TestCase):
    def test_small_short_request_does_not_prepare_calendar(self):
        from test_resources import periodic_resource, prepared, literal as word_literal
        from unittest.mock import patch
        for periods in ((3, 5), (11, 13), (28,)):
            raw, initial = periodic_resource(periods)
            plan, program, values, _ = prepared(raw, initial)
            solver = plan.parts[0].word.solver()
            self.assertLessEqual(len(solver.word.program), 32)
            with patch.object(type(solver), '_ordinary_calendar', side_effect=AssertionError('unused calendar')):
                self.assertEqual(plan.apply(values, 3), word_literal(program, values, 3))
            self.assertIsNone(solver._calendar)

    def test_large_short_request_keeps_calendar_dispatch(self):
        from test_resources import periodic_resource, prepared, literal as word_literal
        raw, initial = periodic_resource((252,))
        plan, program, values, _ = prepared(raw, initial)
        solver = plan.parts[0].word.solver()
        self.assertEqual(len(solver.word.program), 256)
        self.assertEqual(plan.apply(values, 3), word_literal(program, values, 3))
        self.assertIsNotNone(solver._calendar)

    def test_sqlite_keeps_unprepared_and_learned_calendar_paths(self):
        from test_resources import periodic_resource, prepared, literal as word_literal, L0
        from unittest.mock import patch
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as folder:
            for learned in (False, True):
                raw, initial = periodic_resource((3, 5))
                plan, program, values, labels = prepared(raw, initial)
                plan.apply(values, 3)
                if learned:
                    self.assertIsNone(plan.first_zero(values, labels[0]))
                self.assertEqual(plan.parts[0].word.solver()._calendar is not None, learned)
                path = Path(folder)/(str(learned)+'.sqlite3')
                plan.pool.save(path)
                with patch('components._split', side_effect=AssertionError('recipe rebuilt')):
                    restored = Pool(path).analyze(plan.pid, L0)
                    solver = restored.parts[0].word.solver()
                    self.assertEqual(solver._calendar is not None, learned)
                    known = solver._calendar
                    self.assertEqual(restored.apply(values, 3), word_literal(program, values, 3))
                    self.assertIs(solver._calendar, known)

    def test_learned_two_phase_kernel_does_not_solve_a_later_giant_threshold(self):
        from test_resources import prepared
        from unittest.mock import patch
        rows = macro_word()
        rows = rows[:2]+(((1, 7), (), (4,)), ((4,), (), (1,)))+rows[2:]
        fuel = (1 << 5000)+7
        initial = {0: 2, 1: 3, 2: 5, 3: fuel, 4: 0, 5: 0, 6: 0, 7: fuel}
        plan, _, values, labels = prepared(rows, initial)
        self.assertIsNotNone(plan.first_zero(values, labels[3]))
        with patch('resources._crossing', side_effect=AssertionError('root after earlier small reserve')):
            for small, first in ((3, 2), (16, 3)):
                selected = list(values)
                selected[labels[3]] = small
                self.assertEqual(plan.first_zero(selected, labels[3]), first)

    def test_learned_two_phase_kernel_keeps_short_horizons_cheap(self):
        from test_resources import prepared
        from unittest.mock import patch
        fuel = (1 << 5000)+7
        plan, _, values, labels = prepared(macro_word(), {0: 2, 1: 3, 2: 5, 3: fuel, 4: 0, 5: 0, 6: 0})
        self.assertIsNotNone(plan.first_zero(values, labels[3]))
        with patch('resources._crossing', side_effect=AssertionError('root beyond safe horizon')):
            for horizon in (3, 4, 7, 31, 127, 128, 129, 1000):
                self.assertEqual(plan.apply(values, horizon), macro_state(horizon, fuel, labels))

    def test_two_phase_binomial_thresholds_and_sqlite(self):
        from test_resources import prepared, L0
        from test_d0_sqlite import Native
        for phase in (0, 1):
            count = (1 << 129)+phase
            k, tail = divmod(count, 2)
            cost = 5*k+5*k*k+tail*(2+5*k)
            for offset in (-1, 0, 1):
                fuel = cost+offset
                plan, _, values, labels = prepared(macro_word(), {0: 2, 1: 3, 2: 5, 3: fuel, 4: 0, 5: 0, 6: 0})
                first = count+int(offset > 0)
                self.assertEqual(plan.first_zero(values, labels[3]), first)
                for horizon in (count-1, count, count+1, count+2):
                    self.assertEqual(plan.apply(values, horizon), macro_state(horizon, fuel, labels))
                    result = plan.evaluate(values, horizon, stop_variable=labels[3])
                    self.assertEqual(result.steps, min(horizon, first))
                    self.assertEqual(result.values, macro_state(min(horizon, first), fuel, labels))
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as folder:
            path = Path(folder)/'macro.sqlite3'
            plan.pool.save(path)
            with Native() as native:
                native.request('load "'+path.as_posix()+'"')
                meta = native.request(f'analyze {plan.pid} 0 - - -')
                vector = f'{len(values)} '+' '.join(map(str, values))
                self.assertEqual(tuple(native.request(f"applyl0 {meta['id']} {count+2} {vector}")['values']),
                                 macro_state(count+2, fuel, labels))
                self.assertEqual(native.request(f"firstzeroknown {meta['id']} {labels[3]} {vector}")['step'], first)
                native.request('save "'+path.as_posix()+'"')
            restored = Pool(path).analyze(plan.pid, L0)
            self.assertEqual(restored.apply(values, count+2), macro_state(count+2, fuel, labels))
            self.assertEqual(restored.first_zero(values, labels[3]), first)

    def test_two_phase_early_zero_precedes_the_numeric_cycle(self):
        from test_resources import prepared
        from test_nonrenewable import literal as word_literal
        count, fuel = (1 << 129)+7, (1 << 512)+7
        plan, program, values, labels = prepared(macro_word(), {0: 0, 1: 3, 2: 5, 3: fuel, 4: 0, 5: 0, 6: 0})
        self.assertEqual(plan.first_zero(values, labels[1]), 1)
        result = plan.evaluate(values, count, stop_variable=labels[1])
        self.assertEqual(result.steps, 1)
        self.assertEqual(result.values, word_literal(program, values, 1))
        self.assertEqual(plan.apply(values, count), macro_state(count, fuel, labels, a=0))

    def test_two_phase_critical_guard_observes_the_original_pass(self):
        from test_resources import prepared
        from test_nonrenewable import literal as word_literal
        for phase in (0, 1):
            count = (1 << 129)+phase
            k, tail = divmod(count, 2)
            fuel = 5*k+5*k*k+tail*(2+5*k)
            plan, program, values, labels = prepared(macro_word(True), {0: 2, 1: 3, 2: 5, 3: fuel, 4: 0, 5: 0, 6: 0})
            before = macro_state(count-1, fuel, labels)
            critical = word_literal(program, before, 1)
            self.assertEqual(critical[labels[1]], 0)
            self.assertGreater(critical[labels[4]], 0)
            self.assertEqual(plan.first_zero(values, labels[1]), count)
            self.assertEqual(plan.first_zero(values, labels[3]), count)
            result = plan.evaluate(values, count+1, stop_variable=labels[1])
            self.assertEqual(result.steps, count)
            self.assertEqual(result.values, critical)
            self.assertEqual(plan.apply(values, count+2), word_literal(program, critical, 2))

    def test_short_query_after_learning_another_cycle_phase(self):
        from test_reductions import ResourceRouting
        from test_nonrenewable import literal as word_literal
        source, positions = ResourceRouting.clock(31)
        plan = source.solver()
        active = 1 << plan.resources[0]
        plan._route(1 | active | (1 << positions[0]))
        masks = tuple(1 | active | (1 << at) for at in positions)
        mask = max(masks, key=lambda candidate: len(plan._route(candidate)[0]))
        self.assertGreater(len(plan._route(mask)[0]), 3)
        initial = tuple((10**100 if active >> i & 1 else 1) if mask >> i & 1 else 0
                        for i in range(source.width))
        before = len(source.pool._products)
        self.assertEqual(plan._apply(initial, 3), word_literal(source.program, initial, 3))
        self.assertLessEqual(len(source.pool._products)-before, 3)

    def test_many_reserves_share_exact_fibonacci_powers_and_sqlite(self):
        from test_resources import prepared, L0
        count, rows = 32, []
        for reserve in range(2, count+2):
            rows.extend((((0, reserve), (), (count+2,)), ((count+2,), (), (0,))))
        rows.extend((((0,), (), (count+3, count+4)), ((1,), (), (0,)),
                     ((count+3,), (), (0,)), ((count+4,), (), (1,))))
        initial = dict.fromkeys(range(count+5), 0)
        initial[0] = initial[1] = 1
        for reserve in range(2, count+2):
            initial[reserve] = (1 << 300)+reserve
        plan, _, values, labels = prepared(tuple(rows), initial)
        def expected(turns):
            a, b, debit = 1, 1, 0
            for _ in range(turns):
                debit += a
                a, b = a+b, a
            answer = dict(initial)
            answer[0], answer[1] = a, b
            for reserve in range(2, count+2):
                answer[reserve] = max(0, initial[reserve]-debit)
            return tuple(answer[i] for i in sorted(labels, key=labels.get))
        fuel, a, b, debit, first = initial[2], 1, 1, 0, 0
        while debit < fuel:
            debit += a
            a, b = a+b, a
            first += 1
        self.assertEqual(plan.first_zero(values, labels[2]), first)
        for turns in (3, 31, 400, 500):
            self.assertEqual(plan.apply(values, turns), expected(turns))
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as folder:
            path = Path(folder)/'reserves.sqlite3'
            plan.pool.save(path)
            restored = Pool(path).analyze(plan.pid, L0)
            self.assertEqual(restored.first_zero(values, labels[2]), first)
            self.assertEqual(restored.apply(values, 500), expected(500))
            restored.pool.save(path)
            from test_d0_sqlite import Native
            with Native() as native:
                native.request('load "'+path.as_posix()+'"')
                meta = native.request(f'analyze {plan.pid} 0 - - -')
                vector = f'{len(values)} '+' '.join(map(str, values))
                self.assertEqual(tuple(native.request(f"applyl0 {meta['id']} 500 {vector}")['values']), expected(500))
                self.assertEqual(native.request(f"firstzeroknown {meta['id']} {labels[2]} {vector}")['step'], first)
                native.request('save "'+path.as_posix()+'"')
            recovered = Pool(path).analyze(plan.pid, L0)
            self.assertEqual(recovered.apply(values, 500), expected(500))
            self.assertEqual(recovered.first_zero(values, labels[2]), first)

    def test_functional_orbit_sums_and_average_windows_against_literal(self):
        rng = random.Random(2026102034)
        for _ in range(500):
            n = rng.randrange(1, 11)
            following = tuple(rng.randrange(n) for __ in range(n))
            matrix = tuple(tuple(int(j == following[i]) for j in range(n)) for i in range(n))
            rows = tuple(tuple(rng.randrange(3) for __ in range(n)) for ___ in range(rng.randrange(1, 4)))
            sparse = tuple(tuple((j, c) for j, c in enumerate(row) if c) for row in rows)
            values = tuple(rng.randrange(1, 10) for __ in range(n))
            fuel = tuple(rng.randrange(1, 1000) for __ in rows)
            profile = _Functional(following, tuple(range(n)))
            for count in (0, 1, 2, 7, 31):
                state, debit = literal(matrix, rows, values, count)
                self.assertEqual(profile.state(values, count), state)
                self.assertEqual(profile.debit(values, sparse, count), debit)
            if not any(map(any, rows)):
                continue
            expected = 1
            while not any(d >= f for d, f in zip(literal(matrix, rows, values, expected)[1], fuel)):
                expected += 1
            for limit in (0, 1, max(0, expected-1), expected, expected+1, None):
                observed = profile.crossing(values, sparse, fuel, limit)
                self.assertEqual(observed, expected if limit is None or expected <= limit else None)

    def test_diagonal_and_binomial_states_against_literal_matrices(self):
        rng = random.Random(2026102031)
        pool = Pool()
        for _ in range(300):
            n = rng.randrange(1, 8)
            live = tuple(i for i in range(n) if rng.randrange(4)) or (0,)
            diagonal = rng.randrange(2)
            rows = [[0]*n for _ in range(n)]
            for i in live:
                rows[i][i] = rng.randrange(1, 5) if diagonal else 1
                if not diagonal:
                    for j in live:
                        if j > i:
                            rows[i][j] = rng.randrange(4)
            for j in range(n):
                if j not in live:
                    for i in range(n):
                        rows[i][j] = rng.randrange(30)
            matrix = tuple(map(tuple, rows))
            values = tuple(rng.randrange(1, 20) if i in live else 0 for i in range(n))
            operator = get_operator(pool, pool._matrix(matrix), ())
            for count in (0, 1, 2, 7, 31):
                self.assertEqual(operator.state(values, count, None), literal(matrix, (), values, count)[0])
                cap = max(values)+rng.randrange(1, 100)
                self.assertEqual(operator.state(values, count, cap), literal(matrix, (), values, count, cap)[0])

    def test_observer_rows_against_literal_debits_at_each_boundary(self):
        rng = random.Random(2026102032)
        pool = Pool()
        for _ in range(200):
            n = rng.randrange(1, 7)
            matrix = tuple(tuple(int(i == j) if i >= j else rng.randrange(4) for j in range(n))
                           for i in range(n))
            dense = tuple(tuple(rng.randrange(4) for _ in range(n)) for __ in range(rng.randrange(1, 4)))
            sparse = tuple(tuple((j, c) for j, c in enumerate(row) if c) for row in dense)
            values = tuple(rng.randrange(1, 8) for _ in range(n))
            operator = get_operator(pool, pool._matrix(matrix), sparse)
            recipes = operator.observers(values)
            self.assertIsNotNone(recipes)
            for count in (1, 2, 7, 31):
                expected = literal(matrix, dense, values, count)[1]
                observed = tuple(_consumption(recipe, row, values, count, None)
                                 for recipe, row in zip(recipes, sparse))
                self.assertEqual(observed, expected)
                for recipe, row, debit in zip(recipes, sparse, expected):
                    if not debit:
                        continue
                    for fuel in (max(1, debit-1), debit, debit+1):
                        crossing = _crossing(recipe, row, values, fuel)
                        before = literal(matrix, (tuple(dict(row).get(j, 0) for j in range(n)),), values, crossing-1)[1][0]
                        after = literal(matrix, (tuple(dict(row).get(j, 0) for j in range(n)),), values, crossing)[1][0]
                        self.assertLess(before, fuel)
                        self.assertGreaterEqual(after, fuel)

    def test_lifting_honors_all_resource_thresholds_and_query_horizons(self):
        rng = random.Random(2026102033)
        pool = Pool()
        for _ in range(250):
            n = rng.randrange(1, 6)
            matrix = tuple(tuple(int(i == j)+rng.randrange(3) for j in range(n)) for i in range(n))
            dense = tuple(tuple(rng.randrange(3) for _ in range(n)) for __ in range(rng.randrange(1, 4)))
            sparse = tuple(tuple((j, c) for j, c in enumerate(row) if c) for row in dense)
            values = tuple(rng.randrange(1, 8) for _ in range(n))
            fuel = tuple(rng.randrange(1, 5000) for _ in dense)
            if not any(map(any, dense)):
                continue
            expected = 1
            while not any(d >= f for d, f in zip(literal(matrix, dense, values, expected)[1], fuel)):
                expected += 1
            operator = get_operator(pool, pool._matrix(matrix), sparse)
            self.assertIsNone(_lift_crossing(operator, (0,)*n, fuel, None, max(fuel)+1, {}))
            for limit in (0, 1, max(0, expected-1), expected, expected+1, None):
                observed = _lift_crossing(operator, values, fuel, limit, max(fuel)+1, {})
                self.assertEqual(observed, expected if limit is None or expected <= limit else None)


if __name__ == '__main__':
    unittest.main()
