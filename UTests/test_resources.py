"""Independent literal/capped oracles for the extended finite-reserve family.

No production solver helper is used to establish answers. PID normalization is
shared with the codec, while the numerical semantics below are literal.
"""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from itertools import combinations, product
import random
import unittest

from d0 import Pool
from pid import Limits, decode, encode
from test_d0_sqlite import Native

L0 = Limits(max_depth=0)


def step(program, values, cap=None):
    values = list(values)
    for source, guard, target in program:
        if all(values[v] for v in guard):
            amount = min(values[v] for v in source)
            for v in source:
                values[v] -= amount
            for v in target:
                values[v] += amount
                if cap is not None:
                    values[v] = min(values[v], cap)
    return tuple(values)


def literal(program, values, steps):
    for _ in range(steps):
        values = step(program, values)
    return tuple(values)


def finite_certificate(program):
    producers = {}
    for pc, (_, _, targets) in enumerate(program):
        for v in targets:
            producers.setdefault(v, set()).add(pc)
    finite, bounds = set(), {}
    while True:
        added = [pc for pc, (source, _, _) in enumerate(program) if pc not in finite
                 and all(producers.get(v, set()) <= finite for v in source)]
        if not added:
            break
        for pc in added:
            previous = set().union(*(producers.get(v, set()) for v in program[pc][0]))
            bounds[pc] = 1+sum(bounds[i] for i in previous)
        finite.update(added)
    supplied = {v for row in program for role in row for v in role
                if producers.get(v, set()) <= finite}
    admitted = all(supplied.intersection(row[0]) for row in program if len(row[0]) == 2)
    return admitted, supplied, bounds


def first_zeros(program, initial):
    """Finite-state oracle with an intentionally loose global supply bound.

    Finite producer acts double their numeric ancestors' mass at most once per
    act. No delta can consume more than all selected finite supplies combined.
    Saturation above that global amount preserves positivity at every cut.
    This is deliberately much less optimized than the production evaluator.
    """
    admitted, supplied, bounds = finite_certificate(program)
    if not admitted:
        # Used only for the small pair examples whose exact boundary state
        # repeats; no empirical 'NEVER after N steps' is permitted.
        cap = None
    else:
        acts = sum(bounds.values())
        cap = (sum(initial) or 1)*(2*acts+1)*(1 << acts)+1
    values = tuple(min(v, cap) for v in initial) if cap is not None else tuple(initial)
    answers = [0 if not value else None for value in initial]
    seen, time = set(), 0
    while values not in seen:
        if len(seen) >= 20000:
            raise AssertionError('independent oracle unexpectedly large')
        seen.add(values)
        values = step(program, values, cap)
        time += 1
        for i, value in enumerate(values):
            if not value and answers[i] is None:
                answers[i] = time
    return tuple(answers)


def prepared(raw, initial, pool=None):
    number, labels = encode(raw, limits=L0)
    plan = (pool or Pool()).analyze(number, L0)
    values = tuple(initial[v] for v, _ in sorted(labels.items(), key=lambda item: item[1]))
    return plan, decode(number, limits=L0), values, labels


def directed():
    return [
        ('division_1771', (((0,), (), (1,)), ((1, 2), (), (0,))), {0: 3, 1: 2, 2: 17}),
        ('division_2402', (((0, 1), (), (2,)), ((2,), (), (0,))), {0: 3, 1: 17, 2: 2}),
        ('exchange_2420', (((0, 1), (), (2,)), ((2, 3), (), (0,))), {0: 3, 1: 40, 2: 0, 3: 41}),
        ('exchange_second_dies', (((0, 1), (), (2,)), ((2, 3), (), (0,))), {0: 3, 1: 100, 2: 0, 3: 8}),
        ('geometric', (((0, 1), (), (2, 3)), ((2,), (), (0,)), ((3,), (), (0,))), {0: 1, 1: 20, 2: 0, 3: 0}),
        ('shared_reserve', (((0, 1), (), (2,)), ((3, 1), (), (0,)), ((2,), (), (3,))), {0: 2, 1: 29, 2: 1, 3: 3}),
        ('resource_barrier', (((0, 1), (), (2,)), ((2,), (), (0,)), ((1,), (3,), (4,))), {0: 2, 1: 13, 2: 0, 3: 1, 4: 0}),
        ('mutable_guard', (((0, 1), (3,), (2,)), ((2,), (), (0,)), ((3,), (), (4,)), ((4,), (0,), (3,))), {0: 2, 1: 19, 2: 0, 3: 1, 4: 0}),
        ('finite_refill_same_pass', (((0, 1), (), (2,)), ((2,), (), (0,)), ((3,), (), (1,))), {0: 1, 1: 1, 2: 0, 3: 1}),
        ('finite_refill_before', (((3,), (), (1,)), ((0, 1), (), (2,)), ((2,), (), (0,))), {0: 2, 1: 1, 2: 0, 3: 11}),
        ('finite_refill_guard_late', (((0, 1), (), (2,)), ((2,), (), (0,)), ((3,), (4,), (1,)), ((5,), (), (4,))), {0: 2, 1: 1, 2: 0, 3: 7, 4: 0, 5: 1}),
        ('finite_shared_supplier', (((0, 1), (), (2,)), ((2, 3), (), (0,)), ((4,), (), (1, 3))), {0: 3, 1: 5, 2: 0, 3: 7, 4: 11}),
        ('finite_chain', (((0, 1), (), (2,)), ((2,), (), (0,)), ((3,), (), (1,)), ((4,), (), (3,)), ((5,), (), (4,))), {0: 3, 1: 1, 2: 0, 3: 2, 4: 3, 5: 4}),
        ('two_pairs', (((0, 1), (), (2, 3)), ((2, 3), (), (0, 1))), {0: 9, 1: 4, 2: 7, 3: 2}),
        ('pair_resource', (((0, 1), (), (2,)), ((2, 3), (), (0, 1))), {0: 9, 1: 4, 2: 2, 3: 17}),
        ('dead_delta', (((0,), (), (1,)), ((1,), (), (0,)), ((0, 1), (), ())), {0: 3, 1: 5}),
        ('dead_condition', (((2,), (), (3,)), ((0, 1), (2,), (3,)), ((3,), (), (0, 1))), {0: 3, 1: 5, 2: 7, 3: 1}),
    ]


def random_cases(count=65, seed=2026101904):
    """Several deltas may share a reserve and all may feed cyclic carriers."""
    rng = random.Random(seed)
    for _ in range(count):
        carriers = rng.randrange(2, 5)
        reserve = carriers
        supplier = carriers+1
        guard = carriers+2
        width = carriers+3
        rows = []
        for _ in range(rng.randrange(1, 5)):
            source = rng.randrange(carriers)
            dest = rng.choice([v for v in range(carriers) if v != source])
            rows.append(((source, reserve), (guard,) if rng.randrange(3) == 0 else (), (dest,)))
        for source in range(carriers):
            if rng.randrange(2):
                targets = tuple(rng.sample([v for v in range(carriers) if v != source], rng.randrange(min(2, carriers-1)+1)))
                rows.append(((source,), (guard,) if rng.randrange(4) == 0 else (), targets))
        rows.append(((supplier,), (), (reserve,)))
        if rng.randrange(2):
            rows.append(((guard,), (), ()))
        rng.shuffle(rows)
        values = {v: rng.randrange(5) for v in range(width)}
        yield tuple(rows), values


def periodic_resource(periods=(11, 13)):
    """One finite refill waits for a conjunction of independent D0 clocks."""
    from test_nonrenewable import rotation
    rows, values, guards, following = [], {0: 2, 1: 1, 2: 0, 3: 7}, [], 4
    for period in periods:
        positions = tuple(range(following, following+period))
        scratch = following+period
        following = scratch+1
        guards.append(positions[0])
        # Both guards first coincide near the end of the product period.
        values.update({v: int(i == 1) for i, v in enumerate(positions)})
        values[scratch] = 0
        rows.extend(rotation(positions, scratch))
    prefix = (((0, 1), (), (2,)), ((2,), (), (0,)),
              ((3,), tuple(guards), (1,)))
    return prefix+tuple(rows), values


class ResourceTests(unittest.TestCase):
    def test_geometric_crossing_uses_debit_as_well_as_reserve(self):
        raw = tuple(row for reserve in (4, 5, 6, 7, 7)
                    for row in (((0, reserve), (), (1,)), ((1,), (), (0,))))
        raw += (((0,), (), (1, 2)), ((1,), (), (0, 3)), ((2,), (), (0,)), ((3,), (), (0,)))
        fuel = sum(3**step for step in range(31))+1
        initial = {0: 1, 1: 0, 2: 0, 3: 0, 4: fuel, 5: fuel, 6: fuel, 7: fuel+1}
        plan, program, values, labels = prepared(raw, initial)
        stop = labels[7]  # The largest reserve has the highest debit and runs out first.
        under, crossing = (literal(program, values, horizon) for horizon in (30, 31))
        self.assertTrue(all(under[labels[i]] for i in (4, 5, 6, 7)))
        self.assertEqual(crossing[stop], 0)
        self.assertEqual(plan.apply(values, 30), under)
        self.assertEqual(plan.apply(values, 32), literal(program, values, 32))
        event = plan.evaluate(values, 35, stop_variable=stop)
        self.assertEqual((event.values, event.steps, event.first_zero), (crossing, 31, 31))

    def test_resident_reserves_can_answer_a_bounded_date_from_capped_replay(self):
        _, rows, initial = next(case for case in directed() if case[0] == 'shared_reserve')
        plan, program, values, labels = prepared(rows, initial)
        stop = labels[1]
        plan.apply(values, 13)
        date = plan.first_zero_until(values, 257, stop)
        self.assertEqual((date.status, date.steps, date.certificate), ('FOUND', 5, 'specialized-prefix'))
        self.assertTrue(literal(program, values, 4)[stop])
        self.assertEqual(literal(program, values, date.steps)[stop], 0)

    def test_functional_debit_only_applies_the_quota_to_materialized_totals(self):
        from d0_small_power import numeric_budget
        from resources import _Functional

        functional = _Functional((0,), (0,))
        rows = (((0, 1),),)
        with numeric_budget(8):
            self.assertEqual(functional.debit((3,), rows, 85), (255,))
            with self.assertRaisesRegex(RuntimeError, 'limite numerico'):
                functional.debit((3,), rows, 86)
            self.assertEqual(functional.debit((3,), rows, 1 << 80, cap=17), (17,))

    def assert_literal(self, raw, initial):
        plan, program, values, labels = prepared(raw, initial)
        self.assertTrue(plan.complete, (raw, plan))
        for count in (0, 1, 2, 3, 7, 17, 31):
            self.assertEqual(plan.apply(values, count), literal(program, values, count))
        answers = first_zeros(program, values)
        for variable, first in enumerate(answers):
            self.assertEqual(plan.first_zero(values, variable), first, (raw, values, variable))
            count = 19
            actual = count if first is None else min(first, count)
            event = plan.evaluate(values, count, stop_variable=variable)
            self.assertEqual((event.values, event.steps, event.first_zero, event.terminated),
                (literal(program, values, actual), actual, first, first is not None and first <= count))
        return plan, program, values, labels

    def test_directed_families_guards_and_original_cuts(self):
        for name, raw, initial in directed():
            with self.subTest(case=name):
                self.assert_literal(raw, initial)

    def test_shared_resources_finite_producers_and_conditions(self):
        for raw, initial in random_cases():
            with self.subTest(program=raw):
                self.assert_literal(raw, initial)

    def test_boundary_refill_is_not_a_termination(self):
        raw = (((0, 1), (), (2,)), ((2,), (), (0,)), ((3,), (), (1,)))
        plan, _, values, labels = prepared(raw, {0: 1, 1: 1, 2: 0, 3: 1})
        self.assertEqual(plan.first_zero(values, labels[1]), 2)
        self.assertEqual(plan.apply(values, 1), literal(decode(plan.pid, limits=L0), values, 1))

    def test_short_horizon_and_first_zero_do_not_expand_distant_clocks(self):
        raw, initial = periodic_resource()
        plan, program, values, labels = prepared(raw, initial)
        self.assertEqual(plan.apply(values, 3), literal(program, values, 3))
        self.assertLessEqual(plan.pool.stats()['resource_edges'], 7)
        plan, _, values, labels = prepared(raw, initial)
        self.assertEqual(plan.first_zero(values, labels[1]), 1)
        self.assertEqual(plan.pool.stats()['resource_edges'], 0)

    def test_readonly_guard_does_not_inflate_the_fuel_bound(self):
        raw = (((0,), (3,), (1,)), ((1, 2), (3,), (0,)))
        huge = (1 << 100000)+1
        plan, program, values, labels = prepared(raw, {0: 3, 1: 2, 2: 17, 3: huge})
        self.assertEqual(plan.first_zero(values, labels[2]), 4)
        part = next(part for part in plan.parts if part.family == 'delta')
        local_guard = part.local_to_global.index(labels[3])
        self.assertEqual(part.solver().weights[local_guard], 0)
        self.assertEqual(plan.apply(values, 19), literal(program, values, 19))

    def test_long_finite_supply_profile_avoids_python_recursion_limits(self):
        from resources import _profile
        size = 1200
        program = (((0,), (), (1,)), ((1, 2), (), (0,)))+tuple(
            ((v,), (), (v-1,)) for v in range(3, size+3))
        resources, weights = _profile(program, size+3)
        self.assertEqual(resources, (2,))
        self.assertEqual(weights[:2], (0, 0))
        self.assertEqual(weights[2:], (1,)*(size+1))

    def test_constant_division_huge_T_and_huge_fuel(self):
        raw = (((0,), (), (1,)), ((1, 2), (), (0,)))
        fuel = 10**100+7
        plan, _, values, labels = prepared(raw, {0: 3, 1: 0, 2: fuel})
        expected = (fuel+2)//3
        self.assertEqual(plan.first_zero(values, labels[2]), expected)
        self.assertEqual(plan.first_zero(values, labels[0]), expected+1)
        result = plan.apply(values, 10**150)
        self.assertEqual(result[labels[0]], 0)
        self.assertEqual(result[labels[1]], 3)
        self.assertEqual(result[labels[2]], 0)

    def test_stationary_division_with_5000_bit_fuel(self):
        raw = (((0,), (), (1,)), ((1, 2), (), (0,)))
        fuel, horizon = (1 << 5000)+7, 1 << 6000
        plan, _, values, labels = prepared(raw, {0: 3, 1: 0, 2: fuel})
        first = (fuel+2)//3
        self.assertEqual(plan.first_zero(values, labels[2]), first)
        self.assertEqual(plan.first_zero(values, labels[0]), first+1)
        expected = {labels[0]: 0, labels[1]: 3, labels[2]: 0}
        self.assertEqual(plan.apply(values, horizon), tuple(expected[i] for i in range(plan.width)))

    def test_capped_powers_avoid_python_recursion_limits(self):
        from resources import _Capped, get_operator
        pool = Pool()
        operator = get_operator(pool, pool._identity(1), (((0, 1),),))
        capped = _Capped(operator, 7)
        self.assertEqual(capped.square(1200).dot((3,)), ((3,), (7,)))

    def test_geometric_cost_huge_fuel(self):
        raw = (((0, 1), (), (2, 3)), ((2,), (), (0,)), ((3,), (), (0,)))
        exponent = 300
        fuel = (1 << exponent)-1
        plan, _, values, labels = prepared(raw, {0: 1, 1: fuel, 2: 0, 3: 0})
        self.assertEqual(plan.first_zero(values, labels[1]), exponent)
        self.assertEqual(plan.apply(values, 10**100)[labels[0]], 1 << exponent)
        self.assertIsNone(plan.first_zero(values, labels[0]))

    def test_synchronized_pair_guards_all_difference_signs(self):
        raw = (((0, 1), (), (2,)), ((2,), (0,), (3,)), ((2,), (1,), (4,)), ((3,), (), (0, 1)), ((4,), (), (0, 1)))
        pool = Pool()
        for a, b in ((2, 7), (5, 5), (9, 3), (0, 4), (4, 0), (0, 0)):
            self.assert_literal(raw, {0: a, 1: b, 2: 1, 3: 2, 4: 3})
        # The same full positivity mask with different differences must not
        # reuse a guard projection or numeric post-delta result.
        for a, b in ((2, 7), (5, 5), (9, 3), (2, 7)):
            plan, program, values, _ = prepared(raw, {0: a, 1: b, 2: 1, 3: 2, 4: 3}, pool)
            self.assertEqual(plan.apply(values, 31), literal(program, values, 31))

    def test_all_small_exchange_inputs_and_boundary_zeros(self):
        raw = (((0, 1), (), (2,)), ((2, 3), (), (0,)))
        pool = Pool()
        for initial in product(range(3), repeat=4):
            plan, program, values, _ = prepared(raw, dict(enumerate(initial)), pool)
            self.assertEqual(plan.apply(values, 19), literal(program, values, 19))
            self.assertEqual(tuple(plan.first_zero(values, i) for i in range(len(values))), first_zeros(program, values))

    def test_all_two_delta_words_on_four_variables_with_all_legal_guards(self):
        rows = []
        for source in combinations(range(4), 2):
            rest = tuple(v for v in range(4) if v not in source)
            for destinations in range(1 << len(rest)):
                target = tuple(v for i, v in enumerate(rest) if destinations & (1 << i))
                remaining = tuple(v for v in rest if v not in target)
                for conditions in range(1 << len(remaining)):
                    guard = tuple(v for i, v in enumerate(remaining) if conditions & (1 << i))
                    rows.append((source, guard, target))
        pool = Pool()
        for index, raw in enumerate(product(rows, repeat=2)):
            initial = {v: (index+v) % 4 for v in range(4)}
            plan, program, values, _ = prepared(raw, initial, pool)
            self.assertTrue(plan.complete, raw)
            self.assertEqual(plan.apply(values, 17), literal(program, values, 17), raw)
            # Pure two-delta words cannot increase total mass. Their complete
            # exact numeric state therefore gives a finite independent oracle.
            answers = first_zeros(program, values)
            self.assertEqual(tuple(plan.first_zero(values, i) for i in range(len(values))), answers, raw)

    def test_many_deltas_and_masks_above_64_bits(self):
        rows, initial = [], {}
        for i in range(24):
            a, r, b = 3*i, 3*i+1, 3*i+2
            rows.extend((((a, r), (), (b,)), ((b,), (), (a,))))
            initial.update({a: i+1, r: 100+i, b: 0})
        plan, program, values, _ = prepared(tuple(rows), initial)
        self.assertTrue(plan.complete)
        self.assertGreater(plan.width, 64)
        self.assertEqual(plan.apply(values, 10**100), literal(program, values, 110))


class NativeResourceTests(unittest.TestCase):
    def test_directed_apply_and_first_zero_match_independent_oracles(self):
        with Native() as native:
            for name, raw, initial in directed():
                plan, program, values, _ = prepared(raw, initial)
                result = native.request(f'analyze {plan.pid} 0 - - -')
                self.assertTrue(result['complete'], name)
                text = f'{len(values)} '+ ' '.join(map(str, values))
                for count in (0, 1, 2, 7, 31):
                    answer = native.request(f"applyl0 {result['id']} {count} {text}")
                    self.assertEqual(tuple(answer['values']), literal(program, values, count), name)
                for variable, first in enumerate(first_zeros(program, values)):
                    self.assertEqual(native.request(f"firstzeroknown {result['id']} {variable} {text}")['step'], first, (name, variable))

    def test_reused_first_zero_output_is_assigned_on_each_call(self):
        # The benchmark helper reuses one GMP output object, as C++ API callers
        # may do. Each query must assign its answer, rather than add to it.
        with Native() as native:
            for name, raw, initial in directed():
                plan, program, values, _ = prepared(raw, initial)
                meta = native.request(f'analyze {plan.pid} 0 - - -')
                text = f'{len(values)} '+ ' '.join(map(str, values))
                for variable, expected in enumerate(first_zeros(program, values)):
                    result = native.request(f"benchfirstzeroknown {meta['id']} {variable} 7 {text}")
                    self.assertEqual(result['step'], expected, (name, variable))

    def test_short_horizon_and_first_zero_do_not_expand_distant_clocks(self):
        raw, initial = periodic_resource()
        plan, program, values, labels = prepared(raw, initial)
        text = f'{len(values)} '+ ' '.join(map(str, values))
        with Native() as native:
            meta = native.request(f'analyze {plan.pid} 0 - - -')
            observed = native.request(f"applyl0 {meta['id']} 3 {text}")
            self.assertEqual(tuple(observed['values']), literal(program, values, 3))
            self.assertLessEqual(native.request('stats')['resource_nodes'], 7)
        with Native() as native:
            meta = native.request(f'analyze {plan.pid} 0 - - -')
            self.assertEqual(native.request(f"firstzeroknown {meta['id']} {labels[1]} {text}")['step'], 1)
            self.assertLessEqual(native.request('stats')['resource_nodes'], 1)

    def test_stationary_division_with_5000_bit_fuel(self):
        raw = (((0,), (), (1,)), ((1, 2), (), (0,)))
        fuel, horizon = (1 << 5000)+7, 1 << 6000
        plan, _, values, labels = prepared(raw, {0: 3, 1: 0, 2: fuel})
        first = (fuel+2)//3
        text = f'{len(values)} '+ ' '.join(map(str, values))
        with Native() as native:
            meta = native.request(f'analyze {plan.pid} 0 - - -')
            self.assertEqual(native.request(f"firstzeroknown {meta['id']} {labels[2]} {text}")['step'], first)
            self.assertEqual(native.request(f"firstzeroknown {meta['id']} {labels[0]} {text}")['step'], first+1)
            result = native.request(f"applyl0 {meta['id']} {horizon} {text}")['values']
            expected = {labels[0]: 0, labels[1]: 3, labels[2]: 0}
            self.assertEqual(tuple(result), tuple(expected[i] for i in range(plan.width)))

    def test_random_shared_reserves_and_finite_replenishments(self):
        with Native() as native:
            for raw, initial in random_cases(30, 2026101905):
                plan, program, values, _ = prepared(raw, initial)
                result = native.request(f'analyze {plan.pid} 0 - - -')
                self.assertTrue(result['complete'])
                text = f'{len(values)} '+ ' '.join(map(str, values))
                for count in (1, 3, 17):
                    self.assertEqual(tuple(native.request(f"applyl0 {result['id']} {count} {text}")['values']), literal(program, values, count))
                for variable, first in enumerate(first_zeros(program, values)):
                    self.assertEqual(native.request(f"firstzeroknown {result['id']} {variable} {text}")['step'], first)


if __name__ == '__main__':
    unittest.main()
