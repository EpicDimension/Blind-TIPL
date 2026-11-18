"""Independent literal and structural oracles for nonrenewable delta words."""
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

from components import Pending
from d0 import Pool
from pid import Call, Limits, decode, encode


L0 = Limits(max_depth=0)
PURE = (((0, 1), (), (2,)),)
CASCADE = (((0, 1), (), (3,)), ((1, 2), (), (4,)))
SOURCE_ERASED = (((0,), (), (3,)), ((0, 1), (2,), (4,)))
CUT_GUARD = (((2,), (), (3,)), ((0, 1), (3,), (4,)), ((3,), (), (2,)))
# A recurrent ordinary driver consumes a source bank: the private-bank return
# certificate does not apply, and no reached-support row is dead.
UNSUPPORTED = (((0, 1), (), (2,)), ((0,), (), (1, 2)), ((2,), (), (0,)))


def step(program, values):
    """Literal original instruction order, without a matrix or event guide."""
    result = list(values)
    for sources, guards, targets in program:
        if any(result[guard] == 0 for guard in guards):
            continue
        amount = result[sources[0]]
        if len(sources) == 2 and result[sources[1]] < amount:
            amount = result[sources[1]]
        for source in sources:
            result[source] -= amount
        for target in targets:
            result[target] += amount
    return tuple(result)


def literal(program, values, count):
    result = tuple(values)
    for _ in range(count):
        result = step(program, result)
    return result


def sources_never_target(program):
    targets = {v for _, _, row in program for v in row}
    sources = {v for row, _, _ in program if len(row) == 2 for v in row}
    return tuple(sorted(sources)) if sources.isdisjoint(targets) else None


def mask(values):
    return sum(1 << i for i, value in enumerate(values) if value)


def zero_times(program, values):
    """A finite exact abstraction: U quantities and other coordinates' bits.

    This is deliberately an instruction-by-instruction oracle.  It neither
    deletes deltas nor jumps between events, and is used on small quantities.
    """
    frozen = sources_never_target(program)
    if frozen is None:
        raise ValueError("oracle cannot certify renewable delta sources")
    other = tuple(v for v in range(len(values)) if v not in frozen)
    result = [0 if not value else None for value in values]
    current, seen, time = tuple(values), set(), 0
    while True:
        key = tuple(current[v] for v in frozen)+tuple(bool(current[v]) for v in other)
        if key in seen:
            return tuple(result)
        seen.add(key)
        current = step(program, current)
        time += 1
        for variable, value in enumerate(current):
            if not value and result[variable] is None:
                result[variable] = time


def first_event(program, initial_mask):
    """Return (safe whole passes, original pc), or prove that none occurs."""
    width = 1+max(v for row in program for role in row for v in role)
    state, seen, delay = tuple(int(bool(initial_mask & (1 << v))) for v in range(width)), set(), 0
    while mask(state) not in seen:
        seen.add(mask(state))
        current = list(state)
        for pc, (sources, guards, targets) in enumerate(program):
            if len(sources) == 2:
                if all(current[v] for v in sources+guards):
                    return delay, pc
            elif all(current[g] for g in guards):
                amount = current[sources[0]]
                current[sources[0]] = 0
                for target in targets:
                    current[target] += amount
        state = tuple(int(bool(value)) for value in current)
        delay += 1
    return None


def background(program):
    """Independent compact D0 shadow and local->original coordinate map."""
    rows = tuple(row for row in program if len(row[0]) == 1)
    names, normalized = {}, []
    for row in rows:
        groups = []
        for role in row:
            old = sorted(names[v] for v in role if v in names)
            fresh = sorted(v for v in role if v not in names)
            for variable in fresh:
                names[variable] = len(names)
            groups.append(tuple(old+[names[v] for v in fresh]))
        normalized.append(tuple(groups))
    return tuple(normalized), tuple(names)


def prepared(raw, values, pool=None, limits=L0):
    number, labels = encode(raw, limits=limits)
    engine = (pool or Pool()).analyze(number, limits=limits)
    selected = tuple(values[v] for v, _ in sorted(labels.items(), key=lambda pair: pair[1]))
    return engine, decode(number, limits=limits), selected, labels


def rotation(positions, scratch):
    return (((positions[0],), (), (scratch,)),)+tuple(
        ((positions[i],), (), (positions[(i+1) % len(positions)],))
        for i in range(len(positions)-1, 0, -1)) + (((scratch,), (), (positions[1],)),)


def periodic_case(periods=(3, 5), residues=None):
    if residues is None:
        residues = tuple(period-1 for period in periods)
    next_var, cycles, values = 3, [], {0: 5, 1: 9, 2: 7}
    for period, residue in zip(periods, residues):
        positions = tuple(range(next_var, next_var+period))
        scratch = next_var+period
        next_var = scratch+1
        cycles.append((positions, scratch))
        values.update({v: int(i == (-residue) % period) for i, v in enumerate(positions)})
        values[scratch] = 0
    raw = (((0, 1), tuple(positions[0] for positions, _ in cycles), (2,)),)+tuple(
        row for positions, scratch in cycles for row in rotation(positions, scratch))
    return raw, values, cycles


def shared_sink_clocks():
    raw, values, cycles = periodic_case((3, 5, 7, 11, 13))
    values[1000] = 0
    sinks = {positions[0] for positions, _ in cycles}
    body = tuple((s, g, t+(1000,) if s[0] in sinks else t) for s, g, t in raw[1:])
    marker = (raw[0][0], raw[0][1][:2], raw[0][2])
    return marker, body, values, cycles


def crt(a, m, b, n):
    common = math.gcd(m, n)
    if (b-a) % common:
        return None
    multiple = ((b-a)//common * pow(m//common, -1, n//common)) % (n//common)
    return (a+m*multiple) % math.lcm(m, n)


def periodic_expected(values, cycles, steps, delay):
    result = dict(values)
    if delay is not None and steps > delay:
        amount = min(values[0], values[1])
        result[0], result[1], result[2] = values[0]-amount, values[1]-amount, values[2]+amount
    for positions, scratch in cycles:
        for i, variable in enumerate(positions):
            result[positions[(i+steps) % len(positions)]] = values[variable]
        result[scratch] = 0
    return result


def random_programs(seed=2026101901, count=120):
    rng = random.Random(seed)
    for _ in range(count):
        width = rng.randrange(4, 8)
        size_u = rng.randrange(2, min(4, width-1)+1)
        rows = []
        for _ in range(rng.randrange(1, 10)):
            sources = tuple(sorted(rng.sample(range(size_u), 2))) if rng.randrange(2) else (rng.randrange(width),)
            available = [v for v in range(size_u, width) if v not in sources]
            targets = tuple(sorted(rng.sample(available, rng.randrange(min(2, len(available))+1))))
            available = [v for v in range(width) if v not in sources+targets]
            guards = tuple(sorted(rng.sample(available, rng.randrange(min(2, len(available))+1))))
            rows.append((sources, guards, targets))
        if not any(len(row[0]) == 2 for row in rows):
            rows.append(((0, 1), (), (width-1,)))
        raw = tuple(rows)
        yield raw, {v: rng.randrange(4) for v in range(width)}


class NonrenewableTests(unittest.TestCase):
    def test_shared_sink_clocks_use_independent_guides_at_the_original_cut(self):
        marker, body, values, cycles = shared_sink_clocks()
        split = len(cycles[0][0])+1
        for cut in (0, split):
            raw = body[:cut]+(marker,)+body[cut:]
            analysis, program, initial, names = prepared(raw, values)
            plan = analysis.parts[0].solver()
            local = tuple(initial[i] for i in analysis.parts[0].local_to_global)
            expected = first_event(program, mask(initial))
            self.assertEqual(expected, (14 if not cut else 4, cut))
            self.assertIsNone(plan.first_event(mask(local), horizon=expected[0]))
            self.assertEqual(plan.first_event(mask(local), horizon=expected[0]+1), expected)
            self.assertEqual(sorted(reader.last[1][1] for reader in plan._guide_readers.values()), [3, 5])
            self.assertEqual(analysis.pool.stats()['nodes'], 0)
            for horizon in (expected[0], expected[0]+1, 31):
                self.assertEqual(analysis.apply(initial, horizon), literal(program, initial, horizon))
            self.assertEqual(analysis.first_zero(initial, names[0]), expected[0]+1)

    def assert_literal(self, raw, initial):
        plan, program, values, _ = prepared(raw, initial)
        self.assertTrue(plan.complete)
        self.assertTrue(all(part.word.supported for part in plan.parts))
        wanted_zeros = zero_times(program, values)
        for steps in (0, 1, 2, 5, 11):
            self.assertEqual(tuple(plan.apply(values, steps)), literal(program, values, steps))
            for variable, first in enumerate(wanted_zeros):
                self.assertEqual(plan.first_zero(values, variable), first)
                actual = steps if first is None else min(steps, first)
                result = plan.evaluate(values, steps, stop_variable=variable)
                self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                    (literal(program, values, actual), actual, first, first is not None and first <= steps))
        return plan, program, values

    def test_literal_all_shapes_many_deltas_and_mutable_guards(self):
        for raw, values in random_programs():
            with self.subTest(raw=raw, values=values):
                self.assert_literal(raw, values)

    def test_pure_delta_empty_background_preserves_unmentioned_coordinates(self):
        plan, program, values = self.assert_literal(PURE, {0: 5, 1: 9, 2: 8})
        self.assertEqual(plan.apply(values, 10**300), (0, 4, 13))
        self.assertEqual(background(program), ((), ()))
        self.assertEqual(plan.apply_d0(values, 1).indices, ())
        self.assertEqual(plan.parts[0].family, "delta")

    def test_same_mask_quantities_have_different_results_and_first_zeros(self):
        pool = Pool()
        for middle in (9, 10, 9, 10):
            plan, program, values, labels = prepared(CASCADE, {0: 5, 1: middle, 2: 4, 3: 7, 4: 11}, pool)
            self.assertEqual(mask(values), (1 << len(values))-1)
            self.assertEqual(plan.apply(values, 10**100), literal(program, values, 2))
            self.assertEqual(plan.first_zero(values, labels[1]), 1 if middle == 9 else None)

    def test_sources_and_guard_are_checked_at_the_actual_instruction_cut(self):
        for raw, values in ((SOURCE_ERASED, {0: 9, 1: 5, 2: 1, 3: 2, 4: 0}),
                            (CUT_GUARD, {0: 5, 1: 9, 2: 1, 3: 0, 4: 0})):
            plan, program, selected = self.assert_literal(raw, values)
            event = first_event(program, mask(selected))
            self.assertEqual(event, None if raw == SOURCE_ERASED else (0, 1))
            self.assertEqual(plan.apply(selected, 10**100), literal(program, selected, 2))

    def test_source_erasure_at_a_guarded_cut_is_exclusive_before_and_after(self):
        raw, original, _ = periodic_case()
        eraser = ((0,), raw[0][1], (3000,))
        original[3000] = 0
        for before in (False, True):
            program = ((eraser,)+raw if before else (raw[0], eraser)+raw[1:])
            plan, normalized, values, labels = prepared(program, original)
            self.assertEqual(plan.parts[0].solver().first_event(mask(values)), None if before else (14, 0))
            self.assertEqual(plan.apply(values, 31), literal(normalized, values, 31))
            self.assertEqual(plan.first_zero(values, labels[0]), 15)

    def test_first_zero_at_one_does_not_expand_irrelevant_periodic_guides(self):
        for immediate in (False, True):
            raw, original, _ = periodic_case((101, 103), (0, 0) if immediate else (100, 102))
            original[3000] = 0
            raw = (raw[0], ((2,), (), (3000,)))+raw[1:]
            plan, _, values, labels = prepared(raw, original)
            variable = labels[0] if immediate else labels[2]
            import nonrenewable
            with patch("components.Word.prepare", side_effect=AssertionError("early zero prepared background")), \
                    patch.object(nonrenewable.EventPlan, "guide", side_effect=AssertionError("early zero built guide")):
                self.assertEqual(plan.first_zero(values, variable), 1)
                event = plan.evaluate(values, 0, stop_variable=variable)
            self.assertEqual((event.values, event.steps, event.first_zero, event.terminated), (values, 0, 1, False))
            counts = plan.pool.stats()
            for name in ("matrices", "nodes", "successor_computations", "event_observations"):
                self.assertEqual(counts[name], 0, (immediate, name))

    def test_periodic_two_guard_intersection_and_non_coprime_never(self):
        for periods, residues in (((3, 5), (2, 4)), ((4, 6), (3, 5)),
                                  ((4, 6), (3, 0)), ((101, 103), (100, 102))):
            raw, original, cycles = periodic_case(periods, residues)
            plan, _, values, labels = prepared(raw, original)
            delay = crt(residues[0], periods[0], residues[1], periods[1])
            horizons = (0, 1, 14, 15, 10404) if periods == (101, 103) else (0, 1, 14, 15, 10**100+1)
            for steps in horizons:
                expected = periodic_expected(original, cycles, steps, delay)
                expected = tuple(expected[v] for v, _ in sorted(labels.items(), key=lambda pair: pair[1]))
                self.assertEqual(plan.apply(values, steps), expected)
            self.assertEqual(plan.first_zero(values, labels[0]), None if delay is None else delay+1)

    def test_any_number_of_deltas_high_masks_and_huge_values(self):
        raw = tuple(((2*i, 2*i+1), (), (1000,)) for i in range(70))
        original = {1000: 2**521+1}
        for i in range(70):
            original[2*i], original[2*i+1] = i+1, 2*(i+1)
        plan, program, values, labels = prepared(raw, original)
        self.assertEqual(len(plan.parts), 1)
        self.assertEqual(plan.parts[0].word.deltas, 70)
        self.assertGreater(mask(values), 1 << 64)
        self.assertEqual(plan.apply(values, 10**300), literal(program, values, 1))
        self.assertEqual(plan.first_zero(values, labels[0]), 1)
        self.assertIsNone(plan.first_zero(values, labels[1]))

    def test_renewable_source_has_finite_evaluation_and_pending_unlimited_zero(self):
        plan, program, values, _ = prepared(UNSUPPORTED, {0: 5, 1: 9, 2: 8})
        self.assertFalse(plan.complete)
        self.assertFalse(plan.parts[0].word.supported)
        self.assertTrue(plan.available)
        self.assertEqual(plan.apply(values, 1), literal(program, values, 1))
        with self.assertRaises(Pending):
            plan.first_zero(values, 0)
        nr, _, nr_values, _ = prepared(PURE, {0: 5, 1: 9, 2: 8})
        self.assertEqual(nr.mask_after(mask(nr_values), 0), mask(nr_values))
        for initial in (0, mask(nr_values)):
            with self.assertRaises(Pending):
                nr.mask_after(initial, 1)

    def test_invalid_cold_inputs_do_not_prepare_solver_or_background(self):
        for bad in ((-1, 0, 0), (True, 0, 0), (1.0, 0, 0), (1, 2)):
            plan, _, _, _ = prepared(PURE, {0: 5, 1: 9, 2: 8})
            before = plan.pool.stats()
            for operation in (plan.apply, plan.apply_d0, plan.evaluate_known):
                with self.assertRaises((TypeError, ValueError)):
                    operation(bad, 1)
            self.assertEqual(plan.pool.stats(), before)

    def test_zero_time_and_initial_stop_need_no_nonrenewable_plan(self):
        for values in ({0: 5, 1: 9, 2: 8}, {0: 0, 1: 9, 2: 8}):
            plan, _, selected, labels = prepared(PURE, values)
            before = plan.pool.stats()
            self.assertEqual(plan.apply(selected, 0), selected)
            projection = plan.evaluate_known(selected, 0)
            self.assertTrue(projection.complete)
            self.assertEqual(projection.values, selected)
            if not values[0]:
                for operation in (plan.evaluate, plan.evaluate_known):
                    result = operation(selected, 10**300, stop_variable=labels[0])
                    self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                                     (selected, 0, 0, True))
            self.assertEqual(plan.pool.stats(), before)

    def test_first_event_bounds_validate_without_learning_at_zero(self):
        raw, original, _ = periodic_case()
        plan, program, values, _ = prepared(raw, original)
        solver = plan.parts[0].solver()
        before = (dict(solver.hits), dict(solver.observations), plan.pool.stats())
        self.assertIsNone(solver.first_event(mask(values), 0))
        self.assertEqual((solver.hits, solver.observations, plan.pool.stats()), before)
        self.assertIsNone(solver.first_event(mask(values), 14))
        self.assertEqual(solver.first_event(mask(values), 15), (14, 0))
        self.assertEqual(solver.first_event(mask(values)), first_event(program, mask(values)))
        for bad in (-1, True, 1.0):
            with self.assertRaises((ValueError, TypeError)):
                solver.first_event(mask(values), bad)
        with self.assertRaises((ValueError, TypeError)):
            solver.first_event(1 << plan.width, 0)

    def test_one_compact_background_matches_the_deleted_delta_program(self):
        for raw, original in ((PURE, {0: 5, 1: 9, 2: 8}),
                              (SOURCE_ERASED, {0: 9, 1: 5, 2: 1, 3: 2, 4: 0}),
                              periodic_case()[:2]):
            plan, _, _, _ = prepared(raw, original)
            for part in plan.parts:
                if part.family != "delta":
                    continue
                solver = part.solver()
                expected, mapping = background(part.word.program)
                self.assertEqual(solver.mapping, mapping)
                if not expected:
                    self.assertIsNone(solver.background)
                else:
                    self.assertEqual(solver.background.width, len(mapping))
                    self.assertTrue(all(p.family == "D0" for p in solver.background.parts))
                    lifted = {tuple(tuple(mapping[p.local_to_global[v]] for v in role) for role in row)
                              for p in solver.background.parts for row in p.word.program}
                    self.assertEqual(lifted, {row for row in part.word.program if len(row[0]) == 1})

    def test_partial_known_keeps_unsupported_siblings_explicit_and_obeys_stop(self):
        raw = PURE+tuple(tuple(tuple(v+10 for v in role) for role in row) for row in UNSUPPORTED)+(
            ((20,), (99,), (21,)),)
        original = {0: 5, 1: 9, 2: 8, 10: 5, 11: 9, 12: 8, 20: 7, 21: 0, 99: 1}
        plan, program, values, labels = prepared(raw, original)
        self.assertFalse(plan.complete)
        known_names = (0, 1, 2, 20, 21, 99)
        for count in (0, 1, 2, 7):
            result = plan.evaluate_known(values, count)
            indices = tuple(range(plan.width)) if not count else tuple(sorted(labels[v] for v in known_names))
            full = literal(program, values, count)
            self.assertEqual((result.indices, result.values, result.steps, result.first_zero, result.terminated),
                             (indices, tuple(full[i] for i in indices), count, None, False))
            self.assertEqual(result.known_mask, sum(1 << i for i in indices))
            observed = plan.evaluate_known(values, count, stop_variable=labels[0])
            actual = min(count, 1)
            indices = tuple(range(plan.width)) if not actual else tuple(sorted(labels[v] for v in known_names))
            output = literal(program, values, actual)
            self.assertEqual((observed.indices, observed.values, observed.steps, observed.first_zero, observed.terminated),
                             (indices, tuple(output[i] for i in indices), actual, 1, count >= 1))
        for count in (0, 5):
            with self.assertRaises(Pending):
                plan.evaluate_known(values, count, stop_variable=labels[10])
        self.assertNotIn(labels[0], plan.apply_d0(values, 1).indices)

    def test_first_zero_uses_boolean_background_without_huge_numeric_growth(self):
        raw = (((0, 1), (4,), (3,)), ((4,), (), (5,)),
               ((5,), (), (4, 6)), ((6,), (), (5,)))
        original = {0: 2**1024+3, 1: 0, 3: 7, 4: 2**2048+1, 5: 3, 6: 0}
        plan, _, values, labels = prepared(raw, original)
        import nonrenewable
        with patch.object(nonrenewable.EventPlan, "_background_apply", side_effect=AssertionError("numeric first-zero")):
            self.assertIsNone(plan.first_zero(values, labels[4]))
            event = plan.evaluate(values, 0, stop_variable=labels[4])
            self.assertEqual((event.values, event.steps, event.first_zero, event.terminated), (values, 0, None, False))

    def test_nested_body_has_its_own_clock_and_shared_namespace_recipe(self):
        raw = (Call(((100,), (), ()), (Call(((101,), (), ()), (
            Call(((102,), (), ()), PURE),)),)),)
        plan, _, values, _ = prepared(raw, {0: 5, 1: 9, 2: 8, 100: 0, 101: 0, 102: 0}, limits=None)
        self.assertFalse(plan.complete)
        for _ in range(3):
            child = plan.child(0, 0)
            values, plan = child.project(values), child.analysis
        self.assertTrue(plan.complete)
        self.assertEqual(plan.apply(values, 10**300), (0, 4, 13))
        pool = Pool()
        a, _, _, _ = prepared(PURE, {0: 5, 1: 9, 2: 8}, pool, L0)
        b, _, _, _ = prepared(PURE, {0: 5, 1: 9, 2: 8}, pool, None)
        self.assertIs(a.recipe, b.recipe)
        self.assertIs(a.parts[0].solver(), b.parts[0].solver())


class NativeNonrenewableTests(unittest.TestCase):
    def test_native_projects_shared_sink_clocks_at_the_original_cut(self):
        from test_d0_sqlite import Native

        marker, body, values, cycles = shared_sink_clocks()
        for cut in (0, len(cycles[0][0])+1):
            analysis, program, initial, _ = prepared(body[:cut]+(marker,)+body[cut:], values)
            expected = first_event(program, mask(initial))
            with Native() as native:
                meta = native.request(f"analyze {analysis.pid} 0 - - -")
                part = next(p for p in meta['parts'] if p['family'] == 'delta')
                local = mask(initial[v] for v in part['map'])
                word = part['word_id']
                self.assertIsNone(native.request(f"firstevent {word} {local} {expected[0]}")['event'])
                self.assertEqual(native.request(f"firstevent {word} {local} {expected[0]+1}")['event'],
                                 list(expected))
                self.assertEqual(native.request('stats')['nodes'], 0)

    def test_guarded_prefix_checks_sources_at_each_original_delta_cut(self):
        from test_d0_sqlite import Native
        cases = [(SOURCE_ERASED, {0: 9, 1: 5, 2: 1, 3: 2, 4: 0}),
                 (CUT_GUARD, {0: 5, 1: 9, 2: 1, 3: 0, 4: 0})]
        raw, original, _ = periodic_case()
        original[3000] = 0
        eraser = ((0,), raw[0][1], (3000,))
        cases.extend((((eraser,)+raw, original), ((raw[0], eraser)+raw[1:], original)))
        with Native() as native:
            for raw, original in cases:
                py, program, values, _ = prepared(raw, original)
                meta = native.request(f"analyze {py.pid} 0 - - -")
                event = native.request(f"firstevent {meta['parts'][0]['word_id']} {mask(values)}")["event"]
                self.assertEqual(None if event is None else tuple(event), first_event(program, mask(values)))
                output = native.request(f"applyl0 {meta['id']} 31 {len(values)} "+" ".join(map(str, values)))
                self.assertEqual(tuple(output["values"]), literal(program, values, 31))

    def test_first_zero_at_one_avoids_irrelevant_numeric_and_periodic_work(self):
        from test_d0_sqlite import Native
        for immediate in (False, True):
            raw, original, _ = periodic_case((101, 103), (0, 0) if immediate else (100, 102))
            original[3000] = 0
            raw = (raw[0], ((2,), (), (3000,)))+raw[1:]
            py, _, values, labels = prepared(raw, original)
            variable = labels[0] if immediate else labels[2]
            with Native() as native:
                meta = native.request(f"analyze {py.pid} 0 - - -")
                result = native.request(f"firstzeroknown {meta['id']} {variable} {len(values)} "+" ".join(map(str, values)))
                self.assertEqual(result["step"], 1)
                counts = native.request("stats")
                for name in ("matrices", "nodes", "successor_computations", "event_observations"):
                    self.assertEqual(counts[name], 0, (immediate, name))

    def test_many_deltas_high_masks_huge_values_and_partial_supported_projection(self):
        from test_d0_sqlite import Native
        raw = tuple(((2*i, 2*i+1), (), (1000,)) for i in range(70))
        original = {1000: 2**521+1}
        for i in range(70):
            original[2*i], original[2*i+1] = i+1, 2*(i+1)
        py, program, values, _ = prepared(raw, original)
        with Native() as native:
            meta = native.request(f"analyze {py.pid} 0 - - -")
            result = native.request(f"applyl0 {meta['id']} {10**300} {len(values)} "+" ".join(map(str, values)))
            self.assertEqual(tuple(result["values"]), literal(program, values, 1))
            self.assertEqual(meta["parts"][0]["deltas"], 70)
            raw = PURE+tuple(tuple(tuple(v+10 for v in role) for role in row) for row in UNSUPPORTED)+(
                ((20,), (99,), (21,)),)
            original = {0: 5, 1: 9, 2: 8, 10: 5, 11: 9, 12: 8, 20: 7, 21: 0, 99: 1}
            py, program, values, labels = prepared(raw, original)
            meta = native.request(f"analyze {py.pid} 0 - - -")
            self.assertFalse(meta["complete"])
            for count in (0, 1, 7):
                result = native.request(f"applyknown {meta['id']} {count} {len(values)} "+" ".join(map(str, values)))
                known = tuple(range(len(values))) if not count else tuple(sorted(labels[v] for v in (0, 1, 2, 20, 21, 99)))
                expected = literal(program, values, count)
                self.assertEqual((tuple(result["indices"]), tuple(result["values"])), (known, tuple(expected[v] for v in known)))
                result = native.request(f"evaluateknown {meta['id']} {count} {labels[0]} {len(values)} "+" ".join(map(str, values)))
                actual = min(count, 1)
                self.assertEqual((result["steps"], result["first_zero"], result["terminated"]), (actual, 1, count >= 1))

    def test_three_explicit_child_clocks_can_reach_a_nonrenewable_body(self):
        from test_d0_sqlite import Native
        raw = (Call(((100,), (), ()), (Call(((101,), (), ()), (
            Call(((102,), (), ()), PURE),)),)),)
        py, _, values, _ = prepared(raw, {0: 5, 1: 9, 2: 8, 100: 0, 101: 0, 102: 0}, limits=None)
        with Native() as native:
            meta = native.request(f"analyze {py.pid}")
            self.assertFalse(meta["complete"])
            for _ in range(3):
                child = native.request(f"child {meta['id']} 0 0")
                values = tuple(values[v] for v in child["map"])
                meta = child
            self.assertTrue(meta["complete"])
            result = native.request(f"applyl0 {meta['id']} {10**300} {len(values)} "+" ".join(map(str, values)))
            self.assertEqual(tuple(result["values"]), (0, 4, 13))

    def test_independent_literal_values_events_and_future_first_zeros(self):
        from test_d0_sqlite import Native
        with Native() as native:
            for index, (raw, original) in enumerate(random_programs()):
                if index % 3:
                    continue
                py, program, values, _ = prepared(raw, original)
                meta = native.request(f"analyze {py.pid} 0 - - -")
                self.assertTrue(meta["complete"])
                for part in meta["parts"]:
                    self.assertTrue(part["supported"])
                    if part["family"] == "delta":
                        self.assertTrue(part["nonrenewable"])
                        local = tuple(values[v] for v in part["map"])
                        word = next(p.word for p in py.parts if tuple(p.local_to_global) == tuple(part["map"]))
                        event = first_event(word.program, mask(local))
                        actual = native.request(f"firstevent {part['word_id']} {mask(local)}")["event"]
                        self.assertEqual(None if actual is None else tuple(actual), event)
                expected_zeros = zero_times(program, values)
                for count in (0, 1, 2, 7):
                    result = native.request(f"applyl0 {meta['id']} {count} {len(values)} "+" ".join(map(str, values)))
                    self.assertEqual(tuple(result["values"]), literal(program, values, count))
                for variable, expected in enumerate(expected_zeros):
                    actual = native.request(f"firstzeroknown {meta['id']} {variable} {len(values)} "+" ".join(map(str, values)))
                    self.assertEqual(actual["step"], expected)
                    result = native.request(f"evaluateknown {meta['id']} 0 {variable} {len(values)} "+" ".join(map(str, values)))
                    self.assertEqual((tuple(result["values"]), result["steps"], result["first_zero"], result["terminated"]),
                                     (values, 0, expected, expected == 0))

    def test_crt_intersections_huge_horizon_and_same_mask_different_quantities(self):
        from test_d0_sqlite import Native
        with Native() as native:
            for periods, residues in (((3, 5), (2, 4)), ((4, 6), (3, 0)), ((101, 103), (100, 102))):
                raw, original, cycles = periodic_case(periods, residues)
                py, _, values, labels = prepared(raw, original)
                meta = native.request(f"analyze {py.pid} 0 - - -")
                delay = crt(residues[0], periods[0], residues[1], periods[1])
                count = 10404 if periods == (101, 103) else 10**100+1
                result = native.request(f"applyl0 {meta['id']} {count} {len(values)} "+" ".join(map(str, values)))
                expected = periodic_expected(original, cycles, count, delay)
                self.assertEqual(tuple(result["values"]), tuple(expected[v] for v, _ in sorted(labels.items(), key=lambda pair: pair[1])))
            for middle in (9, 10, 9):
                py, program, values, labels = prepared(CASCADE, {0: 5, 1: middle, 2: 4, 3: 7, 4: 11})
                meta = native.request(f"analyze {py.pid} 0 - - -")
                result = native.request(f"applyl0 {meta['id']} {10**100} {len(values)} "+" ".join(map(str, values)))
                self.assertEqual(tuple(result["values"]), literal(program, values, 2))
                self.assertEqual(native.request(f"firstzeroknown {meta['id']} {labels[1]} {len(values)} "+
                                                " ".join(map(str, values)))["step"], 1 if middle == 9 else None)

    def test_horizon_zero_does_not_prepare_background_or_event_plan(self):
        from test_d0_sqlite import Native
        raw, original, _ = periodic_case()
        py, _, values, _ = prepared(raw, original)
        with Native() as native:
            meta = native.request(f"analyze {py.pid} 0 - - -")
            part = next(part for part in meta["parts"] if part["nonrenewable"])
            local = tuple(values[v] for v in part["map"])
            before = native.request("stats")
            self.assertIsNone(native.request(f"firstevent {part['word_id']} {mask(local)} 0")["event"])
            self.assertEqual(native.request("stats"), before)
            self.assertIsNone(native.request(f"firstevent {part['word_id']} {mask(local)} 14")["event"])
            self.assertEqual(native.request(f"firstevent {part['word_id']} {mask(local)} 15")["event"], [14, 0])

    def test_errors_do_not_convert_unknown_masks_or_renewable_sources_to_results(self):
        from test_d0_sqlite import Native
        py, _, values, _ = prepared(PURE, {0: 5, 1: 9, 2: 8})
        with Native() as native:
            meta = native.request(f"analyze {py.pid} 0 - - -")
            word = meta["parts"][0]["word_id"]
            for command in (f"maskl0 {meta['id']} {mask(values)} 1",
                            f"firstzerol0 {meta['id']} {mask(values)} 0",
                            f"firstevent {word} {1 << meta['width']} 0"):
                self.assertIn("error", native.request(command, allow_error=True))
            unsupported, program, other, _ = prepared(UNSUPPORTED, {0: 5, 1: 9, 2: 8})
            pending = native.request(f"analyze {unsupported.pid} 0 - - -")
            self.assertFalse(pending["complete"])
            result = native.request(f"applyl0 {pending['id']} 1 {len(other)} "+" ".join(map(str, other)))
            self.assertEqual(tuple(result["values"]), literal(program, other, 1))


if __name__ == "__main__":
    unittest.main()
