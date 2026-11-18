"""Consumed-core homogeneity proves dates without constructing huge outputs."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
from unittest.mock import patch
import tempfile
import unittest

from d0 import Pool
from l0_generic import GenericPlan
from test_l0_generic import static_routes
from l0_words import Ledger
from pid import Limits, encode
import l0_clocks


HERE = Path(__file__).resolve().parents[1]


def rotation(period, changing_guard=False):
    a, b, da, db, guard, output = range(period, period+6)
    bank = 1 if period > 1 else a
    rows = [((0, bank), (guard,), (da, db)),
            ((da,), (), (0,)), ((db,), (), (bank,)),
            ((0,), (), (a, b))]
    rows.extend(((i,), (), (i-1,)) for i in range(1, period))
    rows.extend((((a,), (), (period-1,)),
                 ((b,), (), (period-1, guard if changing_guard else output))))
    values = [0]*(period+6)
    values[:period] = [i+1 for i in range(period)]
    values[guard] = not changing_guard
    values[output] = 7
    return tuple(rows), tuple(map(int, values))


def literal(rows, values, horizon, stop=None):
    values = list(values)
    if stop is not None and not values[stop]:
        return tuple(values), 0, True
    for step in range(1, horizon+1):
        for sources, guards, targets in rows:
            if all(values[g] for g in guards):
                amount = min(values[v] for v in sources)
                for variable in sources:
                    values[variable] -= amount
                for variable in targets:
                    values[variable] += amount
        if stop is not None and not values[stop]:
            return tuple(values), step, True
    return tuple(values), horizon, False


class ProjectiveDatesTests(unittest.TestCase):
    def test_dynamic_ray_proves_global_stop_and_reconstructs_warm_state(self):
        from l0_dynamic import DynamicLimits, advance

        horizon = 32768
        for period in (17, 33):
            rows, values = rotation(period)
            with self.subTest(period=period):
                plan = GenericPlan(rows, len(values))
                warmed = plan.run(values, 4096, 0)
                self.assertGreater(warmed.stats['regions'], 0)
                answer = plan.first_zero_global(values, 0)
                self.assertEqual((answer.status, answer.steps), ('NEVER', period))
                self.assertEqual(answer.stats.get('dynamic_ray'), 1)
                full = plan.run(values, horizon, 0)
                self.assertEqual((full.values, full.steps, full.terminated), literal(rows, values, horizon, 0))
                self.assertEqual(full.stats.get('dynamic_ray'), 1)
                self.assertLess(full.stats['literal_passes'], 2*period)

                limited = advance(rows, values, horizon, 0, limits=DynamicLimits(output_bits=128))
                self.assertFalse(limited.complete)
                self.assertEqual(limited.values, literal(rows, values, limited.steps, 0)[0])
                self.assertEqual(limited.status, 'NEVER')

    def test_native_ray_remains_available_after_warming_regions(self):
        from test_d0_sqlite import Native

        for period in (17, 33):
            rows, initial = rotation(period)
            number, names = encode(rows, limits=Limits(max_depth=0))
            values = tuple(initial[v] for v, _ in sorted(names.items(), key=lambda item: item[1]))
            text = ' '.join(map(str, (len(values), *values)))
            stop = names[0]
            with self.subTest(period=period), Native() as native:
                identifier = native.request(f'analyze {number} 0 - - -')['id']
                native.request(f'applyl0 {identifier} 4096 {text}')
                zero = native.request(f'firstzeroglobal {identifier} {stop} {text}')
                self.assertEqual(zero, {'status': 'NEVER', 'steps': period})
                full = native.request(f'evaluatel0 {identifier} 32768 {stop} {text}')
                expected = literal(rows, initial, 32768, 0)
                ordered = tuple(expected[0][v] for v, _ in sorted(names.items(), key=lambda item: item[1]))
                self.assertEqual((tuple(full['values']), full['steps'], full['terminated']),
                                 (ordered, 32768, False))

    @static_routes
    def test_odd_and_even_periods_prove_never_without_a_giant_power(self):
        power = l0_clocks.scalar_power
        def limited(base, exponent):
            if base > 1 and exponent.bit_length() > 32:
                raise AssertionError('a date proof constructed an enormous output')
            return power(base, exponent)
        horizon = 1 << 20000
        for period in (1, 2, 3, 5, 17, 33):
            rows, values = rotation(period)
            budgets = ((0, 0), (0, 65536))
            if period in (17, 33):
                budgets += ((65536, 8 << 20),)
            for nodes, budget in budgets:
                with self.subTest(period=period, nodes=nodes, budget=budget):
                    plan = GenericPlan(rows, len(values), ledger=Ledger(nodes, budget))
                    self.assertIsNone(plan.certificate())
                    with patch.object(l0_clocks, 'scalar_power', limited):
                        answer = plan.run_bounded(values, horizon, 0)
                    self.assertEqual((answer.status, answer.steps), ('NEVER', horizon))
                    self.assertEqual(answer.stats.get('ray_proofs'), 1)
                    self.assertLess(answer.stats.get('literal_passes', horizon), 8192)
                    self.assertIsNone(plan.first_zero_global(values, 0))

    def test_wide_numeric_rejection_keeps_the_same_date_guarantee(self):
        rows, values = rotation(3)
        values += (0,)*(65537-len(values))
        plan = GenericPlan(rows, len(values), ledger=Ledger(65536, 8 << 20))
        self.assertIsNone(plan.certificate())
        for horizon in (0, 1, 7, 33, 129):
            expected = literal(rows, values, horizon, 0)
            full = plan.run(values, horizon, 0)
            self.assertEqual((full.values, full.steps, full.terminated), expected)
        power = l0_clocks.scalar_power
        def limited(base, exponent):
            if base > 1 and exponent.bit_length() > 32:
                raise AssertionError('a wide date proof constructed a giant output')
            return power(base, exponent)
        with patch.object(l0_clocks, 'scalar_power', limited):
            answer = plan.run_bounded(values, 1 << 20000, 0)
        self.assertEqual((answer.status, answer.steps), ('NEVER', 1 << 20000))
        self.assertEqual(answer.stats.get('ray_proofs'), 1)
        self.assertLess(answer.stats.get('literal_passes', 8192), 8192)

    def test_original_pc_dates_guards_and_full_states(self):
        for period, changing in ((1, False), (3, False), (3, True), (5, False)):
            rows, initial = rotation(period, changing)
            entries = (initial, tuple(value << 257 for value in initial),
                       tuple(value if variable != 0 else 0 for variable, value in enumerate(initial)))
            for values in entries:
                plan = GenericPlan(rows, len(values), ledger=Ledger(0, 0))
                for horizon in (0, 1, 17, 129, 1025):
                    for stop in range(len(values)):
                        expected = literal(rows, values, horizon, stop)
                        answer = plan.run_bounded(values, horizon, stop)
                        self.assertEqual(answer.status == 'FOUND', expected[2])
                        if expected[2]:
                            self.assertEqual(answer.steps, expected[1])
                        full = plan.run(values, horizon, stop)
                        self.assertEqual((full.values, full.steps, full.terminated), expected)
        # Empty inside the pass, restored before STOP is observed.
        rows, values = rotation(1)
        self.assertEqual(literal(rows, values, 17, 0)[2], False)

    @static_routes
    def test_abstract_big_values_never_enter_the_numeric_ray_test(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)),
                ((1,), (), (3, 4)), ((3,), (), (1,)), ((4,), (), (1,)))
        horizon = (1 << 4096)+101
        plan = GenericPlan(rows, 5, ledger=Ledger(0, 0))
        self.assertEqual(plan.certificate().method, 'rate')
        with patch('l0_generic._ray_scale', side_effect=AssertionError('BIG reached a numeric ray')):
            self.assertEqual(plan.run_bounded((1, 3, 0, 0, 0), horizon, 0).status, 'UP_TO')
        rows += (((5,), (), (7, 8)), ((6,), (), (5,)), ((7,), (), (6,)))
        plan = GenericPlan(rows, 9, ledger=Ledger(0, 0))
        values = (1, 0, 0, 0, 0, 1, 2, 0, horizon*horizon)
        with patch('l0_generic._ray_scale', side_effect=AssertionError('BIG reached a numeric ray')):
            self.assertEqual(plan.run_bounded(values, horizon, 0).status, 'NEVER')

    def test_sqlite_preserves_ephemeral_proof_and_full_evaluation(self):
        for period, budget in ((3, 0), (17, 8 << 20), (33, 8 << 20)):
            with self.subTest(period=period, budget=budget):
                rows, values = rotation(period)
                limits = Limits(max_depth=0)
                number, names = encode(rows, limits=limits)
                canonical = tuple(values[old] for old, new in sorted(names.items(), key=lambda item: item[1]))
                with tempfile.TemporaryDirectory(dir=HERE/'build') as folder:
                    path = Path(folder)/'ray.sqlite3'
                    pool = Pool()
                    pool._l0_ledger = Ledger(65536 if budget else 0, budget)
                    analysis = pool.analyze(number, limits)
                    part = next(part for part in analysis.parts if names[0] in part.local_to_global)
                    local = tuple(canonical[v] for v in part.local_to_global)
                    stop = part.local_to_global.index(names[0])
                    warm = part.word.generic().run_bounded(local, 129 if budget else 4096, stop)
                    self.assertEqual(warm.status, 'UP_TO' if budget else 'NEVER')
                    pool.save(path)
                    restored = Pool(path)
                    analysis = restored.analyze(number, limits)
                    part = next(part for part in analysis.parts if names[0] in part.local_to_global)
                    plan = part.word.generic()
                    answer = plan.run_bounded(local, 1 << 20000, stop)
                    self.assertEqual(answer.status, 'NEVER')
                    self.assertEqual(answer.stats.get('proofs', 0), 0)
                    full = plan.run(local, 129, stop)
                    self.assertEqual((full.values, full.steps, full.terminated),
                                     literal(part.word.program, local, 129, stop))
                    if not budget:
                        self.assertEqual(restored._l0_ledger.bytes, 0)


if __name__ == '__main__':
    unittest.main()
