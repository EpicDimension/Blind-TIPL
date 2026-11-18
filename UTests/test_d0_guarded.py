"""Independent literal checks for every flat, nonnegative D0 instruction shape.

The oracle records decisions on a representative of a zero face, then runs
basis vectors with that fixed instruction trace.  It never calls the engine's
symbolic compiler, Boolean successor, matrix product or fact simplifier.
"""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from itertools import product
import random
import unittest
from unittest.mock import patch

from d0 import Pool
from pid import Limits, decode, encode


L0D0 = Limits(max_depth=0, max_deltas=0)
CYCLE_RAW = (
    ((0,), (3,), (1, 2)), ((2,), (3,), (1,)),
    ((1,), (4,), (0, 2)), ((2,), (4,), (1,)),
    ((1,), (4,), (0, 2)), ((2,), (4,), (0,)),
    ((3,), (), (5,)), ((4,), (), (3,)), ((5,), (), (4,)),
)
MUTABLE_RAW = (((0,), (2,), (1,)), ((2,), (), ()),
               ((3,), (), (0,)))
DOUBLE_RAW = (((0,), (4, 5), (1,)), ((2,), (4,), (3,)))
REFILL_RAW = (((0,), (2,), (1,)), ((3,), (), (2,)))
WITNESS_RAW = (((0,), (2,), (1,)), ((3,), (), (0,)),
               ((0,), (2,), (1,)))
BOUND_CASES = ((2841358311571677606493, 1, 0, 1), (715176517203704982051, 4, 2, None))


def width(program):
    return 1+max((v for instruction in program for role in instruction
                  for v in role), default=-1)


def mask_of(values):
    return sum(1 << i for i, value in enumerate(values) if value)


def literal(program, values, steps=1, *, record=False, decisions=None):
    result, trace = list(map(int, values)), []
    fixed = iter(decisions) if decisions is not None else None
    for _ in range(steps):
        for sources, guards, targets in program:
            if len(sources) != 1 or len(guards) > 2:
                raise ValueError("oracle accepts only current L0 D0 syntax")
            take = (next(fixed) if fixed is not None else
                    all(result[guard] > 0 for guard in guards))
            trace.append(take)
            if take:
                source = sources[0]
                amount, result[source] = result[source], 0
                for target in targets:
                    result[target] += amount
    value = tuple(result)
    return (value, tuple(trace)) if record else value


def identity(size):
    return tuple(tuple(int(i == j) for j in range(size))
                 for i in range(size))


def matrix_tuple(matrix):
    return tuple(tuple(map(int, row)) for row in matrix)


def matvec(matrix, values):
    return tuple(sum(a*b for a, b in zip(row, values)) for row in matrix)


def on_face(matrix, mask):
    """Coefficients outside the input face have no semantic constraint."""
    return tuple(tuple(int(value) if mask & (1 << j) else 0
                       for j, value in enumerate(row)) for row in matrix)


def multiply(left, right):
    return tuple(tuple(sum(left[i][k]*right[k][j]
                           for k in range(len(left)))
                       for j in range(len(left)))
                 for i in range(len(left)))


def selected_matrix(program, mask):
    size = width(program)
    representative = tuple(int(bool(mask & (1 << i))) for i in range(size))
    _, decisions = literal(program, representative, record=True)
    columns = [literal(program, column, decisions=decisions)
               for column in identity(size)]
    return tuple(tuple(columns[j][i] for j in range(size))
                 for i in range(size))


def ordered_power(program, mask, steps):
    result = identity(width(program))
    for _ in range(steps):
        matrix = selected_matrix(program, mask)
        result = multiply(matrix, result)
        mask = mask_of(matvec(matrix, tuple(int(bool(mask & (1 << i)))
                                           for i in range(len(matrix)))))
    return result


def orbit(program, mask):
    states, positions = [], {}
    size = width(program)
    while mask not in positions:
        positions[mask] = len(states)
        states.append(mask)
        mask = mask_of(literal(program, tuple(int(bool(mask & (1 << i)))
                                             for i in range(size))))
    return tuple(states), positions[mask]


def first_zero(program, mask, variable):
    states, _ = orbit(program, mask)
    return next((t for t, state in enumerate(states)
                 if not state & (1 << variable)), None)


def canonical_cycle(states, prefix):
    cycle = states[prefix:]
    offset = cycle.index(min(cycle))
    return cycle[offset:]+cycle[:offset], (-offset) % len(cycle)


def cook_raw(pool, raw, limits=L0D0):
    number, labels = encode(raw, limits=limits)
    program = decode(number, limits=limits)
    return pool.cook(number, limits=limits), program, labels


def remap(values, labels):
    result = [0]*len(labels)
    for original, normalized in labels.items():
        result[normalized] = values[original]
    return tuple(result)


def sample_programs():
    seen = 0
    for number in range(1, 2001):
        program = decode(number, limits=L0D0)
        if any(row[1] for row in program) and width(program) <= 6:
            yield number, program
            seen += 1
            if seen == 72:
                break
    rng = random.Random(814203)
    for size in (3, 4, 5, 6):
        for length in (2, 5, 12):
            for _ in range(3):
                raw = []
                for _ in range(length):
                    roles = rng.sample(range(size), size)
                    guards = rng.randrange(min(2, size-1)+1)
                    targets = rng.randrange(min(2, size-1-guards)+1)
                    raw.append(((roles[0],), tuple(roles[1:1+guards]),
                                tuple(roles[1+guards:1+guards+targets])))
                number, _ = encode(raw, limits=L0D0)
                yield number, decode(number, limits=L0D0)


class GuardedD0Tests(unittest.TestCase):
    def test_public_stop_bounds_and_learned_dates(self):
        for pid, mask, variable, expected in BOUND_CASES:
            with self.subTest(pid=pid):
                pool = Pool()
                analysis = pool.analyze(pid, Limits(max_depth=0))
                prepared = analysis.parts[0].word.prepared
                flow = prepared.flow
                values = tuple(2 if mask & (1 << i) else 0 for i in range(analysis.width))
                self.assertEqual(first_zero(flow.program, mask, variable), expected)
                date = analysis.first_zero_until(values, 1 << 96, variable)
                self.assertEqual(date.status, "NEVER" if expected is None else "FOUND")
                self.assertEqual(date.certificate, "D0-bounds")
                self.assertEqual(flow.nodes, {})
                self.assertEqual(flow.zeros, {})
                self.assertEqual(analysis.first_zero(values, variable), expected)
                self.assertIn((mask, variable), flow.zeros)
                with patch.object(type(flow), "_stop_bound", side_effect=AssertionError("known date reclassified")):
                    self.assertEqual(analysis.first_zero(values, variable), expected)
                    self.assertEqual(analysis.first_zero_until(values, 1, variable).status, date.status)
    def assert_path(self, engine, program, mask):
        states, prefix = orbit(program, mask)
        view = engine.trajectory(mask)
        cycle, phase = canonical_cycle(states, prefix)
        self.assertEqual(tuple(view.states), states)
        self.assertEqual(tuple(view.prefix), states[:prefix])
        self.assertEqual(tuple(view.cycle), cycle)
        self.assertEqual(view.phase, phase)
        self.assertEqual(len(view.states), len(states))
        for steps in (0, 1, 2, 7, 31, 10**100):
            index = steps if steps < len(states) else prefix+(steps-prefix) % (len(states)-prefix)
            self.assertEqual(engine.mask_after(mask, steps), states[index])
        for variable in range(engine.width):
            self.assertEqual(engine.first_zero(mask, variable),
                             first_zero(program, mask, variable))

    def test_literal_all_shapes_and_small_faces(self):
        pool = Pool()
        shapes = set()
        for number, program in sample_programs():
            engine = pool.cook(number, limits=L0D0)
            shapes.update(tuple(map(len, row)) for row in program)
            size = width(program)
            self.assertEqual(engine.width, size)
            for mask in range(1 << size):
                values = tuple((i+2)*int(bool(mask & (1 << i)))
                               for i in range(size))
                with self.subTest(pid=number, mask=mask):
                    expected = literal(program, values, 7)
                    self.assertEqual(tuple(engine.apply(values, 7)), expected)
                    self.assertEqual(on_face(engine.matrix_for(mask), mask),
                                     on_face(selected_matrix(program, mask), mask))
                    self.assert_path(engine, program, mask)
        self.assertEqual(shapes, {(1, guards, targets)
                                 for guards, targets in product(range(3), repeat=2)})

    def test_mutable_refilled_guards_and_zero_source_witness(self):
        cases = ((MUTABLE_RAW, (5, 0, 1, 7)),
                 (REFILL_RAW, (5, 0, 0, 1)),
                 (WITNESS_RAW, (0, 0, 1, 5)),
                 (DOUBLE_RAW, (5, 0, 7, 0, 1, 0)))
        for raw, original in cases:
            engine, program, labels = cook_raw(Pool(), raw)
            values = remap(original, labels)
            for steps in (0, 1, 2, 3, 17):
                with self.subTest(raw=raw, steps=steps):
                    self.assertEqual(tuple(engine.apply(values, steps)),
                                     literal(program, values, steps))
            self.assert_path(engine, program, mask_of(values))

    def test_guard_on_sum_means_at_least_one_positive_source(self):
        raw = (((0,), (), (2, 3)), ((3,), (), (0,)),
               ((1,), (2,), (4,)))
        engine, program, labels = cook_raw(Pool(), raw)
        for source, guard in product((0, 1), repeat=2):
            values = remap((source, 5, guard, 0, 0), labels)
            expected = literal(program, values)
            self.assertEqual(tuple(engine.apply(values, 1)), expected)
            self.assertEqual(expected[labels[4]], 5 if source or guard else 0)

    def test_universe_products_and_stops_include_correct_cycle_phase(self):
        for raw, original in ((CYCLE_RAW, (5, 0, 0, 1, 0, 0)),
                              (CYCLE_RAW, (0, 5, 0, 0, 1, 0)),
                              (MUTABLE_RAW, (5, 0, 1, 7))):
            engine, program, labels = cook_raw(Pool(), raw)
            values = remap(original, labels)
            mask = mask_of(values)
            states, prefix = orbit(program, mask)
            universe = engine.universe(mask)
            initial = matrix_tuple(universe.initial_matrix)
            self.assertEqual(on_face(initial, mask),
                             on_face(ordered_power(program, mask, prefix), mask))
            cycle_mask = states[prefix]
            cycle = matrix_tuple(universe.cycle_matrix)
            self.assertEqual(on_face(cycle, cycle_mask),
                             on_face(ordered_power(program, cycle_mask, len(states)-prefix), cycle_mask))
            for variable in range(engine.width):
                first = first_zero(program, mask, variable)
                for steps in (0, 1, 2, 31):
                    actual = steps if first is None else min(steps, first)
                    result = engine.evaluate(values, steps, stop_variable=variable)
                    self.assertEqual(tuple(result.values), literal(program, values, actual))
                    self.assertEqual((result.steps, result.first_zero, result.terminated),
                                     (actual, first, first is not None and first <= steps))

    def test_noncommuting_cycle_every_phase_and_ordered_powers(self):
        engine, program, labels = cook_raw(Pool(), CYCLE_RAW)
        # Original variable masks are 9 <-> 18; encode normalizes first use.
        for initial, odd_factor in (((5, 0, 0, 1, 0, 0), 2),
                                    ((0, 5, 0, 0, 1, 0), 3)):
            values = remap(initial, labels)
            mask = mask_of(values)
            states, prefix = orbit(program, mask)
            self.assertEqual((len(states), prefix), (2, 0))
            first = selected_matrix(program, states[0])
            second = selected_matrix(program, states[1])
            self.assertNotEqual(multiply(first, second), multiply(second, first))
            self.assert_path(engine, program, mask)
            for steps in (0, 1, 2, 3, 10, 31, 1001):
                expected = literal(program, values, steps)
                self.assertEqual(tuple(engine.apply(values, steps)), expected)
                power = matrix_tuple(engine.power_for(mask, steps))
                self.assertEqual(on_face(power, mask),
                                 on_face(ordered_power(program, mask, steps), mask))
                self.assertEqual(matvec(power, values), expected)
                if steps:
                    position = labels[1 if initial[0] else 0] if steps % 2 else labels[0 if initial[0] else 1]
                    self.assertEqual(expected[position], 5*6**(steps//2)*(odd_factor if steps % 2 else 1))

    def test_global_matrix_and_power_reject_conditional_program(self):
        engine, _, _ = cook_raw(Pool(), REFILL_RAW)
        with self.assertRaises((TypeError, ValueError, AttributeError)):
            _ = engine.matrix
        with self.assertRaises((TypeError, ValueError, AttributeError)):
            engine.power(2)

    def test_zero_time_and_initial_stop_do_not_resolve_faces(self):
        pool = Pool()
        engine, _, labels = cook_raw(pool, CYCLE_RAW)
        values = remap((5, 0, 0, 1, 0, 0), labels)
        before = pool.stats()
        root, states = engine.flow.root, len(engine.flow._states)
        self.assertEqual(tuple(engine.apply(values, 0)), values)
        stopped = engine.evaluate(values, 10**100, stop_variable=labels[1])
        self.assertEqual(tuple(stopped.values), values)
        self.assertEqual((stopped.steps, stopped.first_zero, stopped.terminated),
                         (0, 0, True))
        after = pool.stats()
        for name in ("nodes", "successor_computations", "matrix_products"):
            self.assertEqual(after[name], before[name], name)
        self.assertIs(engine.flow.root, root)
        self.assertEqual(len(engine.flow._states), states)
        self.assertFalse(engine.flow._resolved)

    def test_apply_one_is_local_then_requested_orbits_support_warm_reuse(self):
        pool = Pool()
        engine, program, labels = cook_raw(pool, CYCLE_RAW)
        values = remap((5, 0, 0, 1, 0, 0), labels)
        states, _ = orbit(program, mask_of(values))
        self.assertEqual(tuple(engine.apply(values, 1)), literal(program, values))
        self.assertFalse(engine.flow.nodes)
        self.assertFalse(engine.flow.products)
        engine.trajectory(mask_of(values))
        self.assertTrue(set(states).issubset(engine.flow.nodes))
        for mask in states:
            engine.power_for(mask, 31)
            for variable in range(engine.width):
                engine.first_zero(mask, variable)
        before = pool.stats()
        dag_before = len(engine.flow._states)
        for _ in range(4):
            for mask in states:
                engine.trajectory(mask)
                engine.power_for(mask, 31)
                for variable in range(engine.width):
                    engine.first_zero(mask, variable)
        after = pool.stats()
        self.assertEqual(len(engine.flow._states), dag_before)
        for name in ("nodes", "successor_computations", "matrix_products"):
            self.assertEqual(after[name], before[name], name)

    def test_one_pass_learns_a_sparse_face_used_by_the_matrix_reader(self):
        pool = Pool()
        engine, program, labels = cook_raw(pool, CYCLE_RAW)
        values = remap((1 << 220, 0, 0, 1, 0, 0), labels)
        mask = mask_of(values)
        with patch.object(Pool, '_matrix', side_effect=AssertionError('materialized a cold leaf')):
            self.assertEqual(engine.apply(values, 1), literal(program, values))
            leaf = engine.flow._numeric_leaf(mask)
            self.assertIsNone(leaf._matrix)
            self.assertEqual(engine.apply(values, 1), literal(program, values))
        revision = len(engine.flow._states)
        self.assertEqual(on_face(matrix_tuple(engine.matrix_for(mask)), mask),
                         on_face(selected_matrix(program, mask), mask))
        self.assertIsNotNone(leaf._matrix)
        self.assertEqual(len(engine.flow._states), revision)
        self.assertEqual(engine.apply(values, 37), literal(program, values, 37))
        self.assertEqual(engine.apply(values, 1), literal(program, values))

    def test_repeated_dense_face_uses_its_matrix_dot(self):
        width = 12
        a, b, guard = width, width+1, width+2
        raw = tuple(((i,), (guard,), (a,)) for i in range(width)) + tuple(
            (((a if i % 2 == 0 else b),), (), (b if i % 2 == 0 else a, i))
            for i in range(width))
        engine, program, labels = cook_raw(Pool(), raw)
        values = remap((1,)*width+(0, 0, 1), labels)
        self.assertEqual(engine.apply(values, 1), literal(program, values))
        leaf = engine.flow._numeric_leaf(mask_of(values))
        self.assertIsNone(leaf._matrix)
        self.assertEqual(engine.apply(values, 1), literal(program, values))
        self.assertIsNotNone(leaf._matrix)

    def test_one_pass_stop_does_not_open_an_orbit_and_keeps_future_dates(self):
        raw = (((0,), (2,), (1,)), ((2,), (), (0,)))
        engine, program, labels = cook_raw(Pool(), raw)
        values = remap((3, 1, 1), labels)
        stop_now = labels[2]
        with patch.object(type(engine), 'first_zero', side_effect=AssertionError('opened orbit')):
            stopped = engine.evaluate(values, 1, stop_variable=stop_now)
        self.assertEqual((stopped.values, stopped.steps, stopped.first_zero, stopped.terminated),
                         (literal(program, values), 1, 1, True))
        # After this pass coordinate 0 stays positive, so use a transfer chain
        # to check a different program whose first zero is exactly the second pass.
        raw = (((0,), (2,), (1,)), ((3,), (), (0,)))
        engine, program, labels = cook_raw(Pool(), raw)
        values = remap((3, 1, 1, 1), labels)
        stop_later = labels[0]
        result = engine.evaluate(values, 1, stop_variable=stop_later)
        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                         (literal(program, values), 1, 2, False))

    def test_same_leaves_do_not_identify_different_selectors(self):
        pool = Pool()
        # Equal normalization, followed by clearing both controls: the exact
        # two leaf matrices are identical, while their selectors differ.
        prefix, suffix = (((3,), (), (2, 4)),), (((2,), (), ()), ((4,), (), ()))
        raw_p = prefix+(((0,), (2,), (1,)),)+suffix
        raw_q = prefix+(((0,), (4,), (1,)),)+suffix
        p, pp, pl = cook_raw(pool, raw_p)
        q, qp, ql = cook_raw(pool, raw_q)
        self.assertEqual(pl, ql)
        p_matrices = {matrix_tuple(p.matrix_for(mask)) for mask in range(1 << p.width)}
        q_matrices = {matrix_tuple(q.matrix_for(mask)) for mask in range(1 << q.width)}
        self.assertEqual(len(p_matrices), 2)
        self.assertEqual(p_matrices, q_matrices)
        pv = remap((5, 0, 1, 0, 0), pl)
        qv = remap((5, 0, 1, 0, 0), ql)
        self.assertEqual(tuple(p.apply(pv, 1)), literal(pp, pv))
        self.assertEqual(tuple(q.apply(qv, 1)), literal(qp, qv))
        self.assertEqual(p.apply(pv, 1)[pl[1]], 5)
        self.assertEqual(q.apply(qv, 1)[ql[1]], 0)
        self.assertIsNot(p.flow, q.flow)

    def test_masks_beyond_machine_word_and_huge_bounded_answers(self):
        raw = tuple(((i,), (), ()) for i in range(65)) + (((65,), (66,), (67,)),)
        engine, program, labels = cook_raw(Pool(), raw)
        for guard in (0, 1):
            original = [0]*68
            original[65], original[66] = 9, guard
            values = remap(original, labels)
            expected = literal(program, values, 3)
            self.assertEqual(tuple(engine.apply(values, 10**300)), expected)
            self.assert_path(engine, program, mask_of(values))
        zeros = (0,)*engine.width
        self.assertEqual(tuple(engine.apply(zeros, 10**300)), zeros)

    def test_conditional_unipotent_exact_growth_beyond_machine_integers(self):
        raw = (((3,), (), ()), ((1,), (4,), (0, 3)),
               ((3,), (4,), (1,)), ((2,), (4,), (1, 3)),
               ((3,), (4,), (2,)))
        engine, program, labels = cook_raw(Pool(), raw)
        for steps in (1, 2, 31, 1024, 10**100):
            for guard in (0, 1):
                values = remap((2, 3, 5, 7, guard), labels)
                expected = ((2+3*steps+5*steps*(steps-1)//2,
                             3+5*steps, 5, 0, 1) if guard else
                            (2, 3, 5, 0, 0))
                self.assertEqual(tuple(engine.apply(values, steps)), remap(expected, labels))

    def test_long_instruction_stream_is_iterative(self):
        raw = tuple((((0 if i % 2 == 0 else 2),), (1,),
                     ((2 if i % 2 == 0 else 0),)) for i in range(1601))
        engine, program, labels = cook_raw(Pool(), raw)
        for guard in (0, 1):
            values = remap((5, guard, 0), labels)
            self.assertEqual(tuple(engine.apply(values, 17)),
                             literal(program, values, 17))
        self.assertLessEqual(len(engine.flow._states), 4*len(program)+4)

    def test_namespaces_and_input_validation(self):
        pool = Pool()
        raw = (((0,), (1,), (2,)), ((2,), (1,), (0,)))
        for limits in (None, L0D0, Limits(0, 0, 3), Limits(0, 0, 8, 0)):
            engine, program, _ = cook_raw(pool, raw, limits)
            self.assertIs(pool.cook(engine.pid, limits=limits), engine)
            self.assertEqual(tuple(engine.apply((5, 1, 0), 7)),
                             literal(program, (5, 1, 0), 7))
        engine, _, _ = cook_raw(pool, raw)
        for values in ((-1, 0, 0), (True, 0, 0), (1.0, 0, 0), (1, 2)):
            with self.assertRaises((TypeError, ValueError)):
                engine.apply(values)
        for mask in (-1, True, 1.0, 1 << engine.width):
            with self.assertRaises((TypeError, ValueError)):
                engine.trajectory(mask)

    def test_fact_refinement_preserves_exact_models_and_sound_status(self):
        from d0_guarded import Facts
        rng = random.Random(197243)
        for size in range(1, 7):
            for _ in range(60):
                zeros = rng.randrange(1 << size)
                positive = tuple(rng.randrange(1 << size)
                                 for _ in range(rng.randrange(5)))
                negative = tuple((rng.randrange(1 << size), rng.randrange(1 << size))
                                 for _ in range(rng.randrange(6)))
                expected = tuple(mask for mask in range(1 << size)
                                 if not mask & zeros and
                                 all(mask & clause for clause in positive) and
                                 all(not mask & a or not mask & b
                                     for a, b in negative))
                facts = Facts().refine(zeros=zeros, positive=positive, negative=negative)
                if facts is None:
                    self.assertFalse(expected)
                    continue
                self.assertEqual(tuple(mask for mask in range(1 << size)
                                       if facts.accepts(mask)), expected)
                for support in range(1 << size):
                    status = facts.status(support)
                    self.assertIn(status, (None, 0, 1))
                    if status is not None:
                        self.assertTrue(all(bool(mask & support) == bool(status)
                                            for mask in expected))
        # A false conjunction does not identify the particular false guard.
        facts = Facts().refine(negative=((1, 2),))
        self.assertIsNone(facts.status(1))
        self.assertIsNone(facts.status(2))
        self.assertTrue(facts.accepts(1))
        self.assertTrue(facts.accepts(2))
        self.assertFalse(facts.accepts(3))

    def test_invariance_certificates_hold_on_every_accepted_small_face(self):
        for raw in (CYCLE_RAW, MUTABLE_RAW, REFILL_RAW, DOUBLE_RAW, WITNESS_RAW):
            engine, program, _ = cook_raw(Pool(), raw)
            for mask in range(1 << engine.width):
                leaf = engine.flow.resolve(mask)
                if engine.flow._invariant(leaf):
                    for other in range(1 << engine.width):
                        if leaf.facts.accepts(other):
                            values = tuple(int(bool(other & (1 << i)))
                                           for i in range(engine.width))
                            self.assertTrue(leaf.facts.accepts(mask_of(literal(program, values))))


class NativeGuardedMathTests(unittest.TestCase):
    def test_high_masks_and_huge_bounded_outputs(self):
        from test_d0_sqlite import Native
        raw = tuple(((i,), (), ()) for i in range(65)) + (((65,), (66,), (67,)),)
        number, labels = encode(raw, limits=L0D0)
        program = decode(number, limits=L0D0)
        with Native() as native:
            handle = native.request(f"cook {number} 0 0 - -")["id"]
            for guard in (0, 1):
                original = [0]*68
                original[65], original[66] = 9, guard
                values = remap(original, labels)
                self.assertEqual(native.apply(handle, values, 10**300), literal(program, values, 3))
                states, split = orbit(program, mask_of(values))
                route = native.request(f"trajectory {handle} {mask_of(values)}")
                self.assertEqual(tuple(route["states"]), states)
                cycle, phase = canonical_cycle(states, split)
                self.assertEqual((tuple(route["cycle"]), route["phase"]), (cycle, phase))
            unipotent = (((3,), (), ()), ((1,), (4,), (0, 3)),
                         ((3,), (4,), (1,)), ((2,), (4,), (1, 3)),
                         ((3,), (4,), (2,)))
            number, labels = encode(unipotent, limits=L0D0)
            handle = native.request(f"cook {number} 0 0 - -")["id"]
            steps = 10**100
            for guard in (0, 1):
                values = remap((2, 3, 5, 7, guard), labels)
                expected = ((2+3*steps+5*steps*(steps-1)//2,
                             3+5*steps, 5, 0, 1) if guard else
                            (2, 3, 5, 0, 0))
                self.assertEqual(native.apply(handle, values, steps), remap(expected, labels))

    def test_literal_matrix_and_ordered_power(self):
        from test_d0_sqlite import Native
        with Native() as native:
            for index, (number, program) in enumerate(sample_programs()):
                if index % 4:
                    continue
                handle = native.request(f"cook {number} 0 0 - -")["id"]
                size = width(program)
                for mask in range(1 << size):
                    values = tuple((i+2)*int(bool(mask & (1 << i)))
                                   for i in range(size))
                    with self.subTest(pid=number, mask=mask):
                        self.assertEqual(native.apply(handle, values, 7),
                                         literal(program, values, 7))
                        self.assertEqual(on_face(native.request(
                            f"matrixfor {handle} {mask}")["matrix"], mask),
                            on_face(selected_matrix(program, mask), mask))
                        self.assertEqual(on_face(native.request(
                            f"powerfor {handle} {mask} 7")["matrix"], mask),
                            on_face(ordered_power(program, mask, 7), mask))

    def test_noncommuting_cycle_both_phases(self):
        from test_d0_sqlite import Native
        number, labels = encode(CYCLE_RAW, limits=L0D0)
        program = decode(number, limits=L0D0)
        with Native() as native:
            prepared = native.request(f"cook {number} 0 0 - -")
            self.assertTrue(prepared["guarded"])
            self.assertEqual(prepared["matrix"], [])
            handle = prepared["id"]
            for original in ((5, 0, 0, 1, 0, 0), (0, 5, 0, 0, 1, 0)):
                values = remap(original, labels)
                mask = mask_of(values)
                states, split = orbit(program, mask)
                route = native.request(f"trajectory {handle} {mask}")
                cycle, phase = canonical_cycle(states, split)
                self.assertEqual(tuple(route["states"]), states)
                self.assertEqual(tuple(route["cycle"]), cycle)
                self.assertEqual(route["phase"], phase)
                for steps in (0, 1, 2, 3, 31, 1001):
                    self.assertEqual(native.apply(handle, values, steps),
                                     literal(program, values, steps))
                for variable in range(len(values)):
                    result = native.request(f"firstzero {handle} {mask} {variable}")
                    self.assertEqual(result["step"], first_zero(program, mask, variable))
                    for steps in (0, 1, 2, 31):
                        first = first_zero(program, mask, variable)
                        actual = steps if first is None else min(steps, first)
                        stopped = native.request(f"evaluate {handle} {steps} {variable} {len(values)} "+
                                                 " ".join(map(str, values)))
                        self.assertEqual(tuple(stopped["values"]), literal(program, values, actual))
                        self.assertEqual((stopped["steps"], stopped["first_zero"], stopped["terminated"]),
                                         (actual, first, first is not None and first <= steps))
            before = native.request("stats")
            for original in ((5, 0, 0, 1, 0, 0), (0, 5, 0, 0, 1, 0)):
                values = remap(original, labels)
                native.apply(handle, values, 1001)
            after = native.request("stats")
            for key in ("successor_computations", "matrix_products",
                        "symbolic_states", "symbolic_advances"):
                self.assertEqual(after[key], before[key], key)


if __name__ == "__main__":
    unittest.main()
