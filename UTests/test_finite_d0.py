"""Independent finite-supply D0 oracles, without production event helpers."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from itertools import product
import math
import random
import unittest
from unittest.mock import patch

from d0 import Pool
from pid import Limits, decode, encode
from test_d0_guarded import (identity, literal, mask_of, matvec, matrix_tuple,
                            on_face, ordered_power, orbit, width)
from test_d0_sqlite import Native
from test_nonrenewable import rotation


L0D0 = Limits(max_depth=0, max_deltas=0)
CHAIN = (((0,), (7,), (1,)), ((2,), (7,), (0,)),
         ((3,), (7,), (2,)), ((4,), (7,), (3,)))
COMPETING = (((0,), (4,), (1,)), ((0,), (5,), (2,)),
             ((3,), (6,), (0,)))
CUT = (((0,), (2,), (1,)), ((3,), (), (2,)),
       ((4,), (), (0,)), ((2,), (), (5,)))
FROZEN = (((0,), (2,), (1,)), ((3,), (4,), (5,)))


def closure(program):
    """Least finite set; guards deliberately do not enter supply edges."""
    producers = {}
    for pc, (_, _, targets) in enumerate(program):
        for target in targets:
            producers.setdefault(target, set()).add(pc)
    finite = set()
    while True:
        added = {pc for pc, (sources, _, _) in enumerate(program)
                 if len(sources) == 1 and producers.get(sources[0], set()) <= finite}
        if added <= finite:
            return tuple(sorted(finite)), producers
        finite.update(added)


def boolean_pass(program, initial, *, additions=False):
    """Ordered bit interpreter; optional exact positive-addition instruction IDs."""
    current, hits = initial, []
    for pc, (sources, guards, targets) in enumerate(program):
        if len(sources) != 1:
            raise ValueError("D0 oracle requires unary instructions")
        source, = sources
        if current & (1 << source) and all(current & (1 << g) for g in guards):
            current &= ~(1 << source)
            for target in targets:
                current |= 1 << target
                hits.append((pc, target))
    return (current, tuple(hits)) if additions else current


def supply_oracle(program, initial, variable):
    """None: uncertified producers; otherwise last (pass, pc), no add=(0,-1)."""
    finite, producers = closure(program)
    if not producers.get(variable, set()) <= set(finite):
        return None
    seen, current, time, answer = set(), initial, 0, (0, -1)
    while current not in seen:
        seen.add(current)
        current, additions = boolean_pass(program, current, additions=True)
        time += 1
        for pc, target in additions:
            if target == variable:
                answer = time, pc
    return answer


def zero_oracle(program, initial, variable):
    seen, current, time = set(), initial, 0
    while current not in seen:
        if not current & (1 << variable):
            return time
        seen.add(current)
        current = boolean_pass(program, current)
        time += 1
    return None


def first_event_oracle(program, initial):
    finite, _ = closure(program)
    finite = set(finite)
    seen, current, delay = set(), initial, 0
    while current not in seen:
        seen.add(current)
        for pc, (sources, guards, targets) in enumerate(program):
            source, = sources
            if current & (1 << source) and all(current & (1 << g) for g in guards):
                if pc in finite:
                    return delay, pc
                current &= ~(1 << source)
                for target in targets:
                    current |= 1 << target
        delay += 1
    return None


def cook_case(raw, original=None, pool=None):
    number, labels = encode(raw, limits=L0D0)
    program = decode(number, limits=L0D0)
    cooked = (pool or Pool()).cook(number, limits=L0D0)
    original = {v: v+1 for v in labels} if original is None else original
    values = tuple(original[v] for v, _ in sorted(labels.items(), key=lambda item: item[1]))
    return cooked, program, values, labels


def periodic_case(periods=(3, 5), residues=None, *, at_end=False):
    residues = tuple(p-1 for p in periods) if residues is None else residues
    cycles, rows, initial, following = [], [], {0: 13, 1: 7}, 2
    for period, residue in zip(periods, residues):
        positions = tuple(range(following, following+period))
        scratch = following+period
        following = scratch+1
        cycles.append((positions, scratch))
        rows.extend(rotation(positions, scratch))
        initial.update({v: int(i == (-residue) % period) for i, v in enumerate(positions)})
        initial[scratch] = 0
    event = ((0,), tuple(positions[0] for positions, _ in cycles), (1,))
    raw = tuple(rows)+(event,) if at_end else (event,)+tuple(rows)
    return raw, initial, tuple(cycles)


def periodic_values(initial, cycles, count, delay):
    result = dict(initial)
    if delay is not None and count > delay:
        result[1] += result[0]
        result[0] = 0
    for positions, scratch in cycles:
        for i, variable in enumerate(positions):
            result[positions[(i+count) % len(positions)]] = initial[variable]
        result[scratch] = 0
    return result


def crt(a, m, b, n):
    common = math.gcd(m, n)
    if (b-a) % common:
        return None
    return (a+m*((b-a)//common*pow(m//common, -1, n//common) % (n//common))) % math.lcm(m, n)


def random_programs(count=80, seed=2026102001):
    rng = random.Random(seed)
    for _ in range(count):
        size = rng.randrange(3, 8)
        rows = []
        for _ in range(rng.randrange(2, 10)):
            source = rng.randrange(size)
            available = [v for v in range(1, size) if v != source]
            targets = tuple(sorted(rng.sample(available, rng.randrange(min(2, len(available))+1))))
            available = [v for v in range(size) if v not in (source,)+targets]
            guards = tuple(sorted(rng.sample(available, rng.randrange(min(2, len(available))+1))))
            rows.append(((source,), guards, targets))
        # Make every generated program conditional and with a genuine root source.
        rows.append(((0,), (size-1,), (1,)))
        yield tuple(rows), {v: rng.randrange(6) for v in range(size)}


def nonrenewable_case(periods=(3, 5)):
    raw, original, _ = periodic_case(periods)
    shifted = tuple(tuple(tuple(v+10 for v in role) for role in row) for row in raw)
    initial = {v+10: value for v, value in original.items()}
    initial[11] = 0
    return (((0, 1), (11,), (2,)),)+shifted, {0: 5, 1: 9, 2: 7, **initial}


class FiniteD0Tests(unittest.TestCase):
    def check_case(self, raw, original):
        engine, program, values, _ = cook_case(raw, original)
        initial = mask_of(values)
        for count in (0, 1, 2, 5, 17):
            expected = literal(program, values, count)
            self.assertEqual(engine.apply(values, count), expected)
            self.assertEqual(engine.mask_after(initial, count), mask_of(expected))
            power = matrix_tuple(engine.power_for(initial, count))
            self.assertEqual(matvec(power, values), expected)
            self.assertEqual(on_face(power, initial), on_face(ordered_power(program, initial, count), initial))
        for variable in range(engine.width):
            first = zero_oracle(program, initial, variable)
            self.assertEqual(engine.first_zero(initial, variable), first)
            event = engine.evaluate(values, 0, stop_variable=variable)
            self.assertEqual((event.values, event.steps, event.first_zero, event.terminated),
                             (values, 0, first, first == 0))
        return engine, program, values

    def test_literal_finite_chains_competing_consumers_and_instruction_cuts(self):
        cases = ((CHAIN, {0: 2, 1: 5, 2: 7, 3: 11, 4: 13, 7: 1}),
                 (COMPETING, {0: 2, 1: 0, 2: 3, 3: 7, 4: 1, 5: 1, 6: 1}),
                 (CUT, {0: 2, 1: 0, 2: 0, 3: 3, 4: 7, 5: 0}),
                 (FROZEN, {0: 2**521+3, 1: 0, 2: 0, 3: 5, 4: 0, 5: 0}))
        for raw, initial in cases:
            with self.subTest(raw=raw):
                self.check_case(raw, initial)

    def test_random_finite_and_cyclic_d0_against_ordered_integer_oracle(self):
        for raw, initial in random_programs():
            with self.subTest(raw=raw, initial=initial):
                self.check_case(raw, initial)

    def test_every_small_mask_preserves_first_zero_and_matrix_faces(self):
        raw = (((0,), (3,), (1,)), ((2,), (4,), (0,)),
               ((3,), (), (5,)), ((5,), (), (3,)))
        engine, program, _, _ = cook_case(raw)
        for initial in range(1 << engine.width):
            values = tuple((v+1)*int(bool(initial & (1 << v))) for v in range(engine.width))
            for count in (1, 2, 9):
                expected = literal(program, values, count)
                self.assertEqual(engine.apply(values, count), expected)
                self.assertEqual(engine.mask_after(initial, count), mask_of(expected))
            for variable in range(engine.width):
                self.assertEqual(engine.first_zero(initial, variable), zero_oracle(program, initial, variable))

    def test_delayed_and_impossible_guards_do_not_populate_cartesian_orbit(self):
        for periods, residues in (((3, 5), (2, 4)), ((4, 6), (3, 0)), ((101, 103), (100, 102))):
            raw, original, cycles = periodic_case(periods, residues)
            engine, _, values, labels = cook_case(raw, original)
            delay = crt(residues[0], periods[0], residues[1], periods[1])
            for count in (0, 1, 14, 15, 10**100+1):
                wanted = periodic_values(original, cycles, count, delay)
                expected = tuple(wanted[v] for v, _ in sorted(labels.items(), key=lambda pair: pair[1]))
                self.assertEqual(engine.apply(values, count), expected)
                self.assertEqual(engine.mask_after(mask_of(values), count), mask_of(expected))
            self.assertEqual(engine.first_zero(mask_of(values), labels[0]), None if delay is None else delay+1)
            self.assertLessEqual(engine.pool.stats()["nodes"], 2*sum(periods)+8)
            self.assertEqual(len(engine.flow.nodes), 0, "finite D0 materialized its joint product orbit")

    def test_guard_observation_uses_the_original_cut_at_end_of_pass(self):
        raw, original, _ = periodic_case((3, 5), (2, 4), at_end=True)
        engine, program, values, labels = cook_case(raw, original)
        expected = zero_oracle(program, mask_of(values), labels[0])
        self.assertEqual(expected, 14)
        self.assertEqual(engine.first_zero(mask_of(values), labels[0]), expected)
        self.assertEqual(engine.apply(values, 21), literal(program, values, 21))

    def test_unconditional_matrix_fast_path_stays_unconditional(self):
        raw = tuple((sources, (), targets) for sources, _, targets in CHAIN)
        engine, program, values, _ = cook_case(raw, {0: 2, 1: 5, 2: 7, 3: 11, 4: 13})
        self.assertFalse(hasattr(engine, "flow"))
        self.assertEqual(engine.apply(values, 10**100), literal(program, values, 4))

    def test_huge_integer_quantities_do_not_change_masks_or_first_zeros(self):
        raw, original, _ = periodic_case()
        original[0] = 2**4096+7
        engine, program, values, labels = cook_case(raw, original)
        self.assertEqual(engine.first_zero(mask_of(values), labels[0]), 15)
        self.assertEqual(engine.apply(values, 31), literal(program, values, 31))

    def test_last_supply_is_exact_for_every_certified_variable_and_mask(self):
        from components import Pending
        raw = (((0,), (3,), (1,)), ((2,), (4,), (0,)),
               ((3,), (), (5,)), ((5,), (), (3,)))
        engine, program, _, _ = cook_case(raw)
        finite, producers = closure(program)
        for variable in range(engine.width):
            certified = producers.get(variable, set()) <= set(finite)
            self.assertEqual(engine.supply_finite(variable), certified)
            for initial in range(1 << engine.width):
                expected = supply_oracle(program, initial, variable)
                if certified:
                    self.assertEqual(engine.last_supply(initial, variable), expected)
                else:
                    with self.assertRaises(Pending):
                        engine.last_supply(initial, variable)

    def test_supply_uses_last_positive_addition_and_instruction_ordinal(self):
        raw = (((0,), (4,), (2,)), ((1,), (4,), (2,)),
               ((2,), (4,), (3,)))
        engine, program, values, labels = cook_case(raw, {0: 5, 1: 7, 2: 0, 3: 0, 4: 1})
        self.assertEqual(engine.last_supply(mask_of(values), labels[2]), (1, 1))
        self.assertEqual(engine.last_supply(mask_of(values), labels[3]), (1, 2))
        self.assertEqual(engine.last_supply(0, labels[3]), (0, -1))
        self.assertEqual(engine.first_zero(mask_of(values), labels[2]), 0)
        self.assertEqual(engine.apply(values, 1), literal(program, values, 1))

    def test_guarded_chain_supplies_can_end_after_multiple_replenishments(self):
        engine, program, values, labels = cook_case(CHAIN, {0: 2, 1: 0, 2: 3, 3: 5, 4: 7, 7: 1})
        self.assertEqual(engine.last_supply(mask_of(values), labels[1]), (4, 0))
        self.assertEqual(engine.last_supply(mask_of(values), labels[0]), (3, 1))
        self.assertEqual(engine.first_zero(mask_of(values), labels[0]), 4)
        self.assertEqual(engine.apply(values, 10**300), literal(program, values, 4))

    def test_uniform_explicit_supply_queries_keep_syntax_despite_same_matrix(self):
        first = (((0,), (), (1,)), ((1,), (), (2,)))
        second = (((0,), (), (1,)), ((0,), (), (2,)), ((1,), (), (2,)))
        pool = Pool()
        a, pa, va, la = cook_case(first, {0: 5, 1: 7, 2: 0}, pool)
        b, pb, vb, lb = cook_case(second, {0: 5, 1: 7, 2: 0}, pool)
        self.assertEqual(a.matrix.tolist(), b.matrix.tolist())
        aw = pool.analyze(a.pid, L0D0).parts[0].word
        bw = pool.analyze(b.pid, L0D0).parts[0].word
        self.assertEqual(aw.last_supply(mask_of(va), la[2]), (1, 1))
        self.assertEqual(bw.last_supply(mask_of(vb), lb[2]), (1, 2))
        # Equal result matrix, different syntax-sensitive original instruction IDs.
        self.assertEqual(aw.last_supply(mask_of(va), la[1]), (1, 0))
        self.assertEqual(bw.last_supply(mask_of(vb), lb[1]), (1, 0))

    def test_supply_and_event_queries_validate_cold_inputs(self):
        engine, _, values, _ = cook_case(CHAIN, {0: 2, 1: 0, 2: 3, 3: 5, 4: 7, 7: 1})
        for bad in (-1, True, 1.0, engine.width):
            with self.assertRaises((TypeError, ValueError)):
                engine.supply_finite(bad)
        for bad in (-1, True, 1.0, 1 << engine.width):
            with self.assertRaises((TypeError, ValueError)):
                engine.last_supply(bad, 0)
        raw, original, _ = periodic_case()
        periodic, program, values, _ = cook_case(raw, original)
        solver, initial = periodic.finite_plan(), mask_of(values)
        self.assertIsNone(solver.first_event(initial, 0))
        self.assertEqual(solver.hits, {})
        self.assertIsNone(solver.first_event(initial, 1))
        self.assertEqual(solver.hits[initial][0], 2)
        self.assertIsNone(solver.first_event(initial, 14))
        self.assertEqual(solver.first_event(initial, 15), (14, 0))
        self.assertEqual(solver.first_event(initial), first_event_oracle(program, initial))

    def test_hot_complete_prefix_avoids_event_loop_with_different_quantities(self):
        import finite_d0
        raw, original, _ = periodic_case()
        engine, program, values, _ = cook_case(raw, original)
        self.assertEqual(engine.apply(values, 31), literal(program, values, 31))
        scaled = tuple(3*value for value in values)
        before = engine.pool.stats()
        with patch.object(finite_d0.FinitePlan, "first_event", side_effect=AssertionError("hot prefix revisited events")), \
                patch.object(finite_d0.FinitePlan, "_link_matrix", side_effect=AssertionError("hot prefix rebuilt matrix")):
            self.assertEqual(engine.apply(scaled, 31), literal(program, scaled, 31))
            self.assertEqual(engine.mask_after(mask_of(values), 31), mask_of(literal(program, values, 31)))
        after = engine.pool.stats()
        for name in ("nodes", "successor_computations", "matrix_products"):
            self.assertEqual(before[name], after[name])

    def test_no_finite_transfers_keeps_original_guarded_engine_and_empty_registry(self):
        raw = (((0,), (2,), (1,)), ((1,), (), (0,)))
        engine, program, values, labels = cook_case(raw, {0: 3, 1: 0, 2: 1})
        self.assertEqual(closure(program)[0], ())
        self.assertIsNone(engine.finite_plan())
        self.assertEqual(engine.apply(values, 31), literal(program, values, 31))
        self.assertEqual(engine.last_supply(mask_of(values), labels[2]), (0, -1))
        self.assertEqual(engine.pool._finite, {})

    def test_strict_nonrenewable_delta_reuses_finite_d0_background_without_expanding_scope(self):
        from test_nonrenewable import (UNSUPPORTED, literal as literal_delta,
                                       prepared, zero_times)
        program, original = nonrenewable_case()
        plan, normalized, values, _ = prepared(program, original)
        self.assertTrue(plan.complete)
        self.assertEqual(plan.apply(values, 31), literal_delta(normalized, values, 31))
        self.assertEqual(tuple(plan.first_zero(values, v) for v in range(plan.width)), zero_times(normalized, values))
        self.assertTrue(plan.pool._finite, "nonrenewable background did not use finite D0")
        pending, _, _, _ = prepared(UNSUPPORTED, {0: 5, 1: 9, 2: 8})
        self.assertFalse(pending.complete)

    def test_many_finite_transfers_preserve_high_masks_huge_values_and_last_pc(self):
        raw = tuple(((v,), (1000,), (1001,)) for v in range(70))
        original = {v: 2**521+v for v in range(70)}
        original.update({1000: 1, 1001: 5})
        engine, program, values, labels = cook_case(raw, original)
        self.assertGreater(mask_of(values), 1 << 64)
        self.assertEqual(engine.apply(values, 10**300), literal(program, values, 1))
        self.assertEqual(engine.last_supply(mask_of(values), labels[1001]), (1, 69))
        self.assertEqual(engine.first_zero(mask_of(values), labels[0]), 1)


class NativeFiniteD0Tests(unittest.TestCase):
    def test_native_ordered_values_masks_powers_first_zero(self):
        with Native() as native:
            cases = [(CHAIN, {0: 2, 1: 5, 2: 7, 3: 11, 4: 13, 7: 1}),
                     (CUT, {0: 2, 1: 0, 2: 0, 3: 3, 4: 7, 5: 0})]+list(random_programs(30))
            for raw, original in cases:
                engine, program, values, _ = cook_case(raw, original)
                description = native.request(f"cook {engine.pid} 0 0 - -")
                handle, initial = description["id"], mask_of(values)
                for count in (0, 1, 2, 5, 17):
                    expected = literal(program, values, count)
                    self.assertEqual(native.apply(handle, values, count), expected)
                    self.assertEqual(native.request(f"mask {handle} {initial} {count}")["mask"], mask_of(expected))
                    power = native.request(f"powerfor {handle} {initial} {count}")["matrix"]
                    self.assertEqual(matvec(power, values), expected)
                for variable in range(engine.width):
                    self.assertEqual(native.request(f"firstzero {handle} {initial} {variable}")["step"],
                                     zero_oracle(program, initial, variable))

    def test_native_large_coprime_background_has_linear_node_count(self):
        raw, original, cycles = periodic_case((101, 103))
        engine, _, values, labels = cook_case(raw, original)
        count, delay = 10**100+1, 10402
        wanted = periodic_values(original, cycles, count, delay)
        expected = tuple(wanted[v] for v, _ in sorted(labels.items(), key=lambda pair: pair[1]))
        with Native() as native:
            handle = native.request(f"cook {engine.pid} 0 0 - -")["id"]
            self.assertEqual(native.apply(handle, values, count), expected)
            self.assertEqual(native.request(f"firstzero {handle} {mask_of(values)} {labels[0]}")["step"], delay+1)
            self.assertLessEqual(native.request("stats")["nodes"], 2*(101+103)+8)


if __name__ == "__main__":
    unittest.main()
