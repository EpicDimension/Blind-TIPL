"""Independent literal, producer-closure and exact first-zero finite-delta tests."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import random
import unittest
from unittest.mock import patch

from components import Pending
from d0 import Pool
from pid import Limits, decode, encode
from test_d0_sqlite import Native
from test_nonrenewable import rotation


L0 = Limits(max_depth=0)
DELTA = ((0, 1), (), (2,))
RELOAD = ((3,), (), (0,))
ONCE = (DELTA, RELOAD)
CHAIN = ONCE+(((4,), (), (3,)), ((5,), (), (4,)))
GUARD_ENABLED = (DELTA, ((3,), (2,), (0,)))
GUARD_CONSUMED = (DELTA, ((3,), (1,), (0,)))
TWO_SOURCES = ONCE+(((4,), (), (1,)),)
SHARED_PRODUCER = (DELTA, ((3,), (), (0, 1)))
MIXED_DAG = (DELTA, RELOAD, ((4, 5), (), (3,)), ((6,), (), (4,)))
Q_REDUCED = (DELTA, ((3,), (4,), (0,)), ((5,), (), (4,)))
RESOURCE_CYCLE = (DELTA, ((2,), (), (1,)))


def mask(values):
    return sum(1 << i for i, value in enumerate(values) if value)


def certificate(program):
    """Slow least closure, independent of the production queue implementation."""
    producers = {}
    for pc, (_, _, targets) in enumerate(program):
        for target in targets:
            producers.setdefault(target, set()).add(pc)
    selected, bounds = set(), {}
    while True:
        following = {pc for pc, (sources, _, _) in enumerate(program)
                     if all(producers.get(v, set()) <= selected for v in sources)}-selected
        if not following:
            break
        for pc in following:
            previous = set().union(*(producers.get(v, set()) for v in program[pc][0]))
            bounds[pc] = 1+sum(bounds[i] for i in previous)
        selected.update(following)
    exact = {v for sources, _, _ in program if len(sources) == 2 for v in sources}
    while True:
        following = exact | {v for sources, _, targets in program if exact.intersection(targets)
                             for v in sources}
        if following == exact:
            break
        exact = following
    return tuple(sorted(selected)), tuple(sorted(exact)), bounds


def admitted(program):
    finite, _, _ = certificate(program)
    return all(pc in finite for pc, row in enumerate(program) if len(row[0]) == 2)


def step(program, values, exact=None):
    """Instruction order and exact min/subtract/add; optional termination abstraction."""
    current, hits = list(values), []
    for pc, (sources, guards, targets) in enumerate(program):
        if any(current[v] == 0 for v in guards):
            continue
        amount = min(current[v] for v in sources)
        if amount:
            hits.append(pc)
        for source in sources:
            current[source] -= amount
        for target in targets:
            current[target] = (current[target]+amount if exact is None or target in exact
                               else int(bool(current[target] or amount)))
    return tuple(current), tuple(hits)


def literal(program, values, count):
    for _ in range(count):
        values, _ = step(program, values)
    return tuple(values)


def zero_times(program, values):
    finite, exact, _ = certificate(program)
    if not all(pc in finite for pc, row in enumerate(program) if len(row[0]) == 2):
        raise ValueError("oracle requires a certified finite-delta program")
    exact = frozenset(exact)
    current = tuple(value if i in exact else int(bool(value)) for i, value in enumerate(values))
    answers, seen, time = [0 if not value else None for value in values], set(), 0
    while current not in seen:
        if len(seen) >= 1 << 18:
            raise AssertionError("test oracle unexpectedly exhausted its state budget")
        seen.add(current)
        current, _ = step(program, current, exact)
        time += 1
        for variable, value in enumerate(current):
            if not value and answers[variable] is None:
                answers[variable] = time
    return tuple(answers)


def first_event(program, initial):
    """First positive delta over the ordinary D0 shadow; no source monotonicity."""
    width = 1+max(v for row in program for role in row for v in role)
    current, seen, delay = tuple(int(bool(initial & (1 << v))) for v in range(width)), set(), 0
    while mask(current) not in seen:
        seen.add(mask(current))
        current = list(current)
        for pc, (sources, guards, targets) in enumerate(program):
            if not all(current[v] for v in sources+guards):
                continue
            if len(sources) == 2:
                return delay, pc
            source, = sources
            amount, current[source] = current[source], 0
            for target in targets:
                current[target] += amount
        current = tuple(int(bool(v)) for v in current)
        delay += 1
    return None


def prepared(raw, original, pool=None):
    number, labels = encode(raw, limits=L0)
    plan = (pool or Pool()).analyze(number, L0)
    values = tuple(original[v] for v, _ in sorted(labels.items(), key=lambda pair: pair[1]))
    return plan, decode(number, limits=L0), values, labels


def periodic_case(periods=(3, 5), residues=(2, 4), *, before=False, finite_background=False,
                  guard_delta=False, empty_source=False):
    values, rows, following, guards = {0: 2, 1: 6, 2: 0, 3: 4}, [], 4, []
    for period, residue in zip(periods, residues):
        positions = tuple(range(following, following+period)); scratch = following+period
        following = scratch+1; guards.append(positions[0])
        values.update({v: int(i == (-residue) % period) for i, v in enumerate(positions)})
        values[scratch] = 0; rows.extend(rotation(positions, scratch))
    reloader = ((3,), () if guard_delta else tuple(guards), (0,))
    delta = (DELTA[0], tuple(guards), DELTA[2]) if guard_delta else DELTA
    if empty_source:
        values[0] = 0
    prefix = (reloader, delta) if before else (delta, reloader)
    if finite_background:
        values[following], values[following+1] = 1, 0
        # A finite D0 transfer supplies a guard of a cyclic background row.
        s, _, d = rows[0]; rows[0] = (s, (following+1,), d)
        prefix += (((following,), (), (following+1,)),)
    return prefix+tuple(rows), values


def delayed_uniform_case(size=24, *, guarded_source=False):
    raw, original = periodic_case((17, 19), (16, 18), guard_delta=True)
    chain = tuple(((1000+i,), (2000,) if guarded_source and not i else (),
                   (999+i if i else 0,)) for i in range(size))
    source, _, targets = raw[2]
    # This read-only guard is outside the quantitative source closure.
    body = ((source, (2000,), targets),)+raw[3:]
    original.update({1000+i: 1 for i in range(size)})
    original[1], original[2000] = 1, 1
    return (raw[0],)+chain+body, original


def uniform_residue_inputs(values, labels, delays):
    """Place one marker in each rotation so that their first meeting is delay."""
    for delay in delays:
        state = list(values)
        for start, period in ((4, 17), (22, 19)):
            for position in range(period):
                state[labels[start+position]] = int(position == -delay % period)
        yield delay, tuple(state)


def cases():
    result = [("once_empty", ONCE, {0: 2, 1: 7, 2: 0, 3: 3}),
        ("once_live", ONCE, {0: 7, 1: 2, 2: 0, 3: 3}),
        ("before", (RELOAD, DELTA), {0: 2, 1: 7, 2: 0, 3: 3}),
        ("guard_enabled", GUARD_ENABLED, {0: 2, 1: 7, 2: 0, 3: 3}),
        ("guard_consumed", GUARD_CONSUMED, {0: 2, 1: 2, 2: 0, 3: 3}),
        ("chain", CHAIN, {0: 1, 1: 20, 2: 0, 3: 2, 4: 3, 5: 4}),
        ("two_sources", TWO_SOURCES, {0: 1, 1: 4, 2: 0, 3: 3, 4: 2}),
        ("shared_producer", SHARED_PRODUCER, {0: 2, 1: 3, 2: 0, 3: 4}),
        ("mixed_DAG", MIXED_DAG, {0: 2, 1: 10, 2: 0, 3: 1, 4: 3, 5: 5, 6: 4}),
        ("Q_reduced", Q_REDUCED, {0: 2, 1: 7, 2: 0, 3: 3, 4: 0, 5: 1})]
    for name, options in (("CRT3_5", {}), ("CRT_before", {"before": True}),
            ("NEVER", {"periods": (4, 6), "residues": (3, 0)}),
            ("delta_late", {"guard_delta": True, "empty_source": True}),
            ("delta_NEVER", {"guard_delta": True, "periods": (4, 6), "residues": (3, 0)}),
            ("conditional_background", {"finite_background": True})):
        raw, values = periodic_case(**options); result.append((name, raw, values))
    return result


def random_programs(count=70, seed=2026102301):
    """Finite mixed producer DAGs, with clocks and conditions at arbitrary cuts."""
    rng = random.Random(seed)
    for index in range(count):
        roots = rng.randrange(3, 6); a, b, y = roots, roots+1, roots+2
        values = {v: rng.randrange(8) for v in range(roots+3)}
        background, clocks, following = [], [], roots+3
        for _ in range(rng.randrange(1, 3)):
            period = rng.randrange(2, 6); positions = tuple(range(following, following+period))
            scratch = following+period; following = scratch+1
            selected = rng.randrange(period)
            values.update({v: int(i == selected) for i, v in enumerate(positions)}); values[scratch] = 0
            clocks.extend(positions); background.extend(rotation(positions, scratch))
        if index % 3 == 0:
            s, _, d = background[0]; background[0] = s, (a,), d
        finite = [((a, b), (), (y,)), ((roots-1,), (), (a,))]
        for _ in range(rng.randrange(1, 6)):
            sources = tuple(sorted(rng.sample(range(roots), rng.choice((1, 1, 2)))))
            available = tuple(range(max(sources)+1, a+1))
            targets = tuple(sorted(rng.sample(available, rng.randrange(min(2, len(available))+1))))
            choices = [v for v in clocks+list(range(roots)) if v not in sources+targets]
            guards = tuple(sorted(rng.sample(choices, rng.randrange(3))))
            finite.append((sources, guards, targets))
        buckets = [[] for _ in range(len(background)+1)]
        for row in finite:
            buckets[rng.randrange(len(buckets))].append(row)
        raw = tuple(row for i in range(len(buckets)) for row in
                    buckets[i]+([background[i]] if i < len(background) else []))
        yield raw, values


class FiniteDeltaTests(unittest.TestCase):
    def test_uniform_projection_shares_squares_for_new_delays(self):
        from finite_delta import SparseOperator, _compose

        raw, initial = delayed_uniform_case(40)
        analysis, _, values, _ = prepared(raw, initial)
        part = next(part for part in analysis.parts if part.family == 'delta')
        plan = part.solver()
        local = tuple(values[v] for v in part.local_to_global)
        ordinary = tuple(row for row in part.word.program if len(row[0]) == 1)
        sources = tuple(local[v] for v in plan.resources)

        plan._uniform_projection(16)
        plan._uniform_projection(32)
        with patch('finite_delta._compose', wraps=_compose) as compose:
            for delay in (16, 32, 16, 32):
                rows = plan._uniform_projection(delay)
                operator = SparseOperator(len(sources), tuple(sorted(rows.items())))
                out = literal(ordinary, local, delay)
                self.assertEqual(operator.apply(sources), tuple(out[v] for v in plan.resources))
            self.assertEqual(compose.call_count, 4)
        self.assertIs(plan._uniform_projection(1 << 96),
                      plan._uniform_projection(len(plan.resources)))

    def test_uniform_delayed_projection_skips_quantitative_finite_links(self):
        for guarded_source in (False, True):
            with self.subTest(guarded_source=guarded_source):
                pool = Pool()
                raw, initial = delayed_uniform_case(guarded_source=guarded_source)
                analysis, rows, values, names = prepared(raw, initial, pool)
                delta = next(part for part in analysis.parts if part.family == 'delta')
                plan = delta.solver()
                local = tuple(values[v] for v in delta.local_to_global)
                start = mask(local)
                self.assertEqual(plan.first_event(start), (322, 0))
                stop = names[1]
                self.assertGreater(literal(rows, values, 322)[stop], 0)
                self.assertEqual(literal(rows, values, 323)[stop], 0)
                self.assertEqual(analysis.first_zero(values, stop), 323)
                operator = plan.projections[start]
                ordinary = tuple(row for row in delta.word.program if len(row[0]) == 1)
                expected = literal(ordinary, local, 322)
                self.assertEqual(operator.apply(tuple(local[v] for v in plan.resources)),
                                 tuple(expected[v] for v in plan.resources))
                if guarded_source:
                    self.assertGreater(pool.stats()['finite_links'], 0)
                else:
                    self.assertEqual(pool.stats()['finite_links'], 0)

    def test_mixed_certificate_minimal_Q_and_unchanged_ordinary_background(self):
        from collections import Counter
        from finite_delta import closure, numeric_variables
        for name, raw, original in cases():
            plan, _, values, _ = prepared(raw, original)
            for part in plan.parts:
                if part.family != "delta":
                    continue
                program = part.word.program
                finite, exact, bounds = certificate(program)
                solver = part.solver()
                self.assertEqual(closure(program), finite)
                self.assertEqual(numeric_variables(program), exact)
                self.assertEqual((solver.finite, solver.resources), (finite, exact))
                ordinary = tuple(row for row in program if len(row[0]) == 1)
                lifted = []
                if solver.background is not None:
                    for background_part in solver.background.parts:
                        lifted.extend(tuple(tuple(solver.mapping[background_part.local_to_global[v]] for v in role)
                                            for role in row) for row in background_part.word.program)
                self.assertEqual(Counter(lifted), Counter(ordinary))
                self.assertEqual(set(solver.mapping), {v for row in ordinary for role in row for v in role})
                if name == "Q_reduced":
                    self.assertLess(len(exact), len({v for pc in finite for v in program[pc][0]}))

    def test_first_delta_event_and_horizons_match_complete_Boolean_orbits(self):
        for name, raw, original in cases():
            plan, _, values, _ = prepared(raw, original)
            for part in plan.parts:
                if part.family != "delta":
                    continue
                solver = part.solver(); program = part.word.program
                local = tuple(values[v] for v in part.local_to_global)
                masks = range(1 << part.word.width) if part.word.width <= 6 else (0, mask(local), (1 << part.word.width)-1)
                for initial in masks:
                    expected = first_event(program, initial)
                    horizons = {0, 1, 17}
                    if expected is not None:
                        horizons.update((expected[0], expected[0]+1))
                    for horizon in sorted(horizons):
                        wanted = expected if expected is not None and expected[0] < horizon else None
                        self.assertEqual(solver.first_event(initial, horizon), wanted, (name, initial, horizon))
                    self.assertEqual(solver.first_event(initial), expected)

    def test_sparse_Q_projection_is_shared_across_masks_and_not_full_width(self):
        raw, original = periodic_case(guard_delta=True, empty_source=True)
        plan, _, values, labels = prepared(raw, original)
        part, = plan.parts; solver = part.solver()
        local = tuple(values[v] for v in part.local_to_global)
        initial = mask(local); delay, _ = solver.first_event(initial)
        operator = solver._projection(initial, delay)
        expected = literal(tuple(row for row in part.word.program if len(row[0]) == 1), local, delay)
        self.assertEqual(operator.apply(tuple(local[v] for v in solver.resources)),
                         tuple(expected[v] for v in solver.resources))
        self.assertEqual(operator.width, len(solver.resources)); self.assertLess(operator.width, part.word.width)
        alternate = list(local)
        output = part.local_to_global.index(labels[2]); alternate[output] = 1
        following = mask(alternate); later, _ = solver.first_event(following)
        second = solver._projection(following, later)
        self.assertIs(operator, second)
        before = plan.pool.stats()
        with patch.object(type(solver), "_leaf_rows", side_effect=AssertionError("warm operator projected again")), \
                patch.object(type(solver), "_project_matrix", side_effect=AssertionError("warm operator rebuilt")):
            self.assertIs(solver._projection(initial, delay), operator)
            self.assertIs(solver._projection(following, later), second)
        for field in ("words", "recipes", "analyses", "finite_delta_projections", "finite_delta_operators"):
            self.assertEqual(plan.pool.stats()[field], before[field])

    def test_large_coprime_guards_use_local_guides_and_sparse_projection(self):
        raw, original = periodic_case((101, 103), (100, 102), guard_delta=True, empty_source=True)
        original[1] = 4
        plan, _, values, labels = prepared(raw, original)
        with patch("d0._Matrix.product", side_effect=AssertionError("first zero composed a full numeric matrix")):
            self.assertEqual(plan.first_zero(values, labels[1]), 10403)
        solver = next(part.solver() for part in plan.parts if part.family == "delta")
        self.assertLessEqual(plan.pool.stats()["nodes"], 2*(101+103)+16)
        self.assertTrue(solver.projections)
        self.assertTrue(all(operator.width == len(solver.resources) < solver.width
                            for operator in solver.projections.values()))

    def test_many_replenishers_never_prepare_a_dense_Q_square(self):
        raw, original = periodic_case((17, 19), (16, 18), guard_delta=True, empty_source=True)
        size = 256
        raw = (raw[0],)+tuple(((1000+i,), (), (0,)) for i in range(size))+raw[2:]
        original.update({1000+i: 1 for i in range(size)}); original[1] = size
        plan, _, values, labels = prepared(raw, original)
        matrix = Pool._matrix
        def bounded(pool, rows):
            if len(rows) > 20:
                raise AssertionError("quantitative source projection prepared a square matrix")
            return matrix(pool, rows)
        with patch.object(Pool, "_matrix", bounded):
            self.assertEqual(plan.first_zero(values, labels[1]), 323)
            self.assertEqual(plan.first_zero(values, labels[1]), 323)
        solver = next(part.solver() for part in plan.parts if part.family == "delta")
        self.assertEqual(len(solver.resources), size+2)
        self.assertTrue(solver.projections)
        self.assertLessEqual(max(sum(len(row) for _, row in op.rows) for op in solver.projections.values()), size+2)

    def test_safe_endpoint_cache_avoids_rewalking_a_long_chain_with_a_sink(self):
        import finite_d0
        raw, original = periodic_case((17, 19), (16, 18), guard_delta=True)
        size, sink = 256, 5000
        rows = tuple(((1000+i,), (), (0 if i == 0 else 999+i, sink)) for i in range(size))
        raw = (raw[0],)+rows+raw[2:]
        original.update({1000+i: 1 for i in range(size)})
        original.update({0: 1, 1: size+1, sink: 1})
        plan, _, values, labels = prepared(raw, original)
        matrix = Pool._matrix
        def bounded(pool, rows):
            if len(rows) > 20:
                raise AssertionError("termination prepared a dense quantitative-source matrix")
            return matrix(pool, rows)
        with patch.object(Pool, "_matrix", bounded):
            self.assertEqual(plan.first_zero(values, labels[0]), 323)
            self.assertEqual(plan.first_zero(values, labels[1]), 323)
        solver = next(part.solver() for part in plan.parts if part.family == "delta")
        self.assertTrue(solver.endpoints)
        before = plan.pool.stats()
        with patch.object(finite_d0.FinitePlan, "_link", side_effect=AssertionError("warm termination replayed ordinary links")):
            for variable in (labels[0], labels[1], labels[0], labels[1]):
                self.assertEqual(plan.first_zero(values, variable), 323)
        for name in ("matrices", "nodes", "matrix_products", "finite_delta_endpoints", "finite_delta_projections"):
            self.assertEqual(plan.pool.stats()[name], before[name])

    def test_strict_nonrenewable_dispatch_does_not_pay_for_the_new_family(self):
        from test_nonrenewable import PURE
        import finite_delta
        with patch.object(finite_delta, "closure", side_effect=AssertionError("strict NR ran mixed classifier")):
            plan, _, values, _ = prepared(PURE, {0: 2, 1: 7, 2: 0})
            self.assertEqual(plan.apply(values, 10**100), (0, 5, 2))
        self.assertFalse(plan.pool._finite_delta); self.assertFalse(plan.pool._finite_delta_ops)

    def assert_literal(self, raw, original):
        plan, program, values, labels = prepared(raw, original)
        self.assertTrue(admitted(program)); self.assertTrue(plan.complete)
        zeros = zero_times(program, values)
        for count in (0, 1, 2, 3, 5, 14, 15, 16, 17, 31):
            self.assertEqual(plan.apply(values, count), literal(program, values, count))
        for variable, first in enumerate(zeros):
            self.assertEqual(plan.first_zero(values, variable), first)
            for count in sorted({0, 1, 17} | ({max(0, first-1), first, first+1} if first is not None else set())):
                actual = count if first is None else min(count, first)
                expected = literal(program, values, actual)
                event = plan.evaluate(values, count, stop_variable=variable)
                self.assertEqual((event.values, event.steps, event.first_zero, event.terminated),
                    (expected, actual, first, first is not None and first <= count))
                known = plan.evaluate_known(values, count, stop_variable=variable)
                self.assertEqual((known.values, known.indices, known.steps, known.first_zero, known.terminated),
                    (expected, tuple(range(plan.width)), actual, first, first is not None and first <= count))
        return plan, program, values, labels

    def test_directed_replenishments_conditions_and_mixed_DAG(self):
        for name, raw, initial in cases():
            with self.subTest(case=name):
                self.assert_literal(raw, initial)

    def test_random_producer_DAGs_and_conditioned_backgrounds(self):
        for raw, values in random_programs():
            self.assert_literal(raw, values)

    def test_same_mask_and_replenishment_quantities_cannot_share_delta_results(self):
        pool = Pool()
        outputs = []
        for a, b, c in ((2, 7, 3), (7, 2, 3), (2, 2, 3), (2, 5, 3), (2, 5, 1)):
            plan, program, values, labels = prepared(ONCE, {0: a, 1: b, 2: 0, 3: c}, pool)
            self.assertEqual(mask(values), 11)
            outputs.append(mask(plan.apply(values, 1)))
            self.assertEqual(plan.apply(values, 31), literal(program, values, 31))
            self.assertEqual(plan.first_zero(values, labels[1]), zero_times(program, values)[labels[1]])
        self.assertGreater(len(set(outputs)), 1)
        a, _, values, labels = prepared(ONCE, {0: 2, 1: 5, 2: 0, 3: 3}, pool)
        self.assertEqual(a.first_zero(values, labels[1]), 2)
        b, _, values, labels = prepared(ONCE, {0: 2, 1: 5, 2: 0, 3: 1}, pool)
        self.assertIsNone(b.first_zero(values, labels[1]))

    def test_source_initially_zero_and_later_replenished_stops_at_zero(self):
        self.assert_literal(ONCE, {0: 0, 1: 7, 2: 0, 3: 3})

    def test_uncovered_cycle_remains_pending_and_mask_queries_stay_nonlinear(self):
        from test_nonrenewable import UNSUPPORTED
        plan, program, values, _ = prepared(UNSUPPORTED, {0: 7, 1: 2, 2: 0})
        self.assertFalse(plan.complete)
        self.assertTrue(plan.available)
        self.assertEqual(plan.apply(values, 1), literal(program, values, 1))
        with self.assertRaises(Pending): plan.first_zero(values, 0)
        accepted, _, values, _ = prepared(ONCE, {0: 2, 1: 7, 2: 0, 3: 3})
        self.assertEqual(accepted.mask_after(mask(values), 0), mask(values))
        with self.assertRaises(Pending): accepted.mask_after(mask(values), 1)

    def test_arbitrary_number_of_deltas_high_masks_and_GMP_sized_quantities(self):
        size, sink = 70, 10000
        raw = tuple(row for i in range(size) for row in
                    (((3*i, 3*i+1), (), (sink,)), ((3*i+2,), (), (3*i,))))
        original = {sink: 2**521+1}
        for i in range(size):
            original.update({3*i: 2**129+i, 3*i+1: 2**132+4*i, 3*i+2: 2**130+3*i})
        plan, program, values, _ = prepared(raw, original)
        self.assertTrue(plan.complete); self.assertGreater(mask(values), 1 << 64)
        self.assertEqual(plan.apply(values, 10**300), literal(program, values, 2))

    def test_bad_cold_inputs_do_not_construct_event_plans(self):
        plan, _, values, _ = prepared(ONCE, {0: 2, 1: 7, 2: 0, 3: 3})
        before = plan.pool.stats()
        for bad in ((-1,)+values[1:], (True,)+values[1:], (1.0,)+values[1:], values[:-1]):
            for operation in (plan.apply, plan.apply_d0, plan.evaluate, plan.evaluate_known):
                with self.assertRaises((ValueError, TypeError)):
                    operation(bad, 31)
        self.assertEqual(plan.pool.stats(), before)


class NativeFiniteDeltaTests(unittest.TestCase):
    def test_native_uniform_projection_with_alternating_delays(self):
        raw, initial = delayed_uniform_case(40)
        analysis, program, values, labels = prepared(raw, initial)
        stop = labels[1]
        delays = (30, 18, 31, 19, 32, 20, 33, 21)
        with Native() as native:
            identifier = native.request(f'analyze {analysis.pid} 0 - - -')['id']
            for delay, state in uniform_residue_inputs(values, labels, delays):
                text = ' '.join(map(str, (len(state), *state)))
                query = native.request(f'evaluatel0 {identifier} 35 {stop} {text}')
                self.assertEqual((tuple(query['values']), query['steps'], query['first_zero']),
                                 (literal(program, state, delay+1), delay+1, delay+1))
            stats = native.request('stats')
            self.assertEqual(stats['finite_delta_projections'], len(delays))
            self.assertEqual(stats['finite_links'], 0)

    def test_native_uniform_delayed_projection_preserves_stop_and_state(self):
        raw, initial = delayed_uniform_case(36)
        analysis, program, values, names = prepared(raw, initial)
        stop = names[1]
        text = ' '.join(map(str, (len(values), *values)))
        with Native() as native:
            identifier = native.request(f'analyze {analysis.pid} 0 - - -')['id']
            self.assertEqual(native.request(f'firstzeroknown {identifier} {stop} {text}'), {'step': 323})
            stats = native.request('stats')
            self.assertEqual(stats['finite_links'], 0)
            self.assertGreater(stats['finite_delta_projections'], 0)
            for horizon in (322, 323, 324):
                out = native.request(f'evaluatel0 {identifier} {horizon} {stop} {text}')
                self.assertEqual((tuple(out['values']), out['steps'], out['first_zero'], out['terminated']),
                                 (literal(program, values, min(323, horizon)), min(323, horizon), 323, horizon >= 323))

    def test_native_profiles_and_first_delta_events_use_the_same_certificate(self):
        with Native() as native:
            for name, raw, original in cases():
                plan, _, values, _ = prepared(raw, original)
                meta = native.request(f"analyze {plan.pid} 0 - - -")
                for part, description in zip(plan.parts, meta["parts"]):
                    if part.family != "delta":
                        continue
                    finite, exact, _ = certificate(part.word.program)
                    profile = native.request(f"deltaprofile {description['word_id']}")
                    self.assertTrue(description["finitely_replenished"])
                    self.assertEqual((tuple(profile["finite"]), tuple(profile["projection"])), (finite, exact))
                    local = tuple(values[v] for v in part.local_to_global); initial = mask(local)
                    expected = first_event(part.word.program, initial)
                    observed = native.request(f"firstevent {description['word_id']} {initial}")["event"]
                    self.assertEqual(None if observed is None else tuple(observed), expected)

    def test_directed_values_first_zeros_and_evaluation_frontiers(self):
        with Native() as native:
            for name, raw, original in cases():
                plan, program, values, _ = prepared(raw, original)
                result = native.request(f"analyze {plan.pid} 0 - - -")
                self.assertTrue(result["complete"], name); handle = result["id"]
                text = f"{len(values)} "+" ".join(map(str, values))
                for count in (0, 1, 2, 3, 14, 15, 16, 31):
                    self.assertEqual(tuple(native.request(f"applyl0 {handle} {count} {text}")["values"]),
                                     literal(program, values, count), name)
                for variable, first in enumerate(zero_times(program, values)):
                    self.assertEqual(native.request(f"firstzeroknown {handle} {variable} {text}")["step"], first)
                    count = 17; actual = count if first is None else min(count, first)
                    expected = literal(program, values, actual)
                    for command in ("evaluatel0", "evaluateknown"):
                        event = native.request(f"{command} {handle} {count} {variable} {text}")
                        self.assertEqual((tuple(event["values"]), event["steps"], event["first_zero"], event["terminated"]),
                            (expected, actual, first, first is not None and first <= count))

    def test_random_mixed_DAGs_match_the_literal_oracle(self):
        with Native() as native:
            for raw, original in random_programs(35):
                plan, program, values, _ = prepared(raw, original)
                result = native.request(f"analyze {plan.pid} 0 - - -")
                self.assertTrue(result["complete"])
                text = f"{len(values)} "+" ".join(map(str, values))
                for count in (0, 1, 2, 5, 17):
                    self.assertEqual(tuple(native.request(f"applyl0 {result['id']} {count} {text}")["values"]),
                                     literal(program, values, count))
                for variable, first in enumerate(zero_times(program, values)):
                    self.assertEqual(native.request(f"firstzeroknown {result['id']} {variable} {text}")["step"], first)


if __name__ == "__main__":
    unittest.main()
