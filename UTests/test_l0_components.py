"""Independent L0 transfer and read/write-connectivity acceptance oracles.

No historical engine is imported.  The connectivity oracle uses graph searches
over explicit adjacency sets, independently of production union/find logic.
"""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from dataclasses import dataclass
from itertools import product
import random
import unittest

from pid import Call, Limits, decode, encode
from d0 import Pool


L0 = Limits(max_depth=0)
MIXED_RAW = (((0,), (6,), (1,)), ((2, 3), (6,), ()),
             ((1,), (6,), (0,)), ((2,), (6,), (3, 4)), ((4,), (6,), (2,)))
LATE_GUARD_RAW = (((0,), (2,), (1,)), ((3, 4), (), (2,)))
READONLY_RAW = (((0,), (2,), (1,)), ((3, 4), (2,), ()), ((3,), (2,), (4, 5)), ((5,), (2,), (3,)))
DELTA_MASK_RAW = (((0, 1), (), (2,)),)
ZERO_ROW_RAW = (((0,), (), (1,)), ((10, 11), (), ()), ((10,), (), (11, 12)), ((12,), (), (10,)))
ERASE_RAW = (((0,), (), ()), ((10, 11), (), ()), ((10,), (), (11, 12)), ((12,), (), (10,)))
DIVERGENT_GUARDS_RAW = tuple(row for base, guard in ((0, 2), (10, 1)) for row in (
    ((base,), (base+1,), (base+2,)),
    ((base+3,), (base+1,), (base+4,)),
    ((base+4,), (base+2,), (base+3,)),
    ((base+3,), (base+guard,), (base,)),
    ((base+1,), (), (base+2,)), ((base,), (), (base+1,)),
    ((base+3,), (), (base+4,)), ((base+4,), (), (base+3,)),
))
ALL_D0_RAW = (
    ((0,), (), (2,)), ((10,), (), (13,)),
    ((1,), (), (0,)), ((12,), (), (10,)),
    ((2,), (), (1,)), ((11,), (), (12,)), ((13,), (), (11,)),
)
TREE_RAW = (
    Call(((0,), (13,), (16,)), (
        ((1,), (), (2,)),
        Call(((3,), (), ()), (
            ((4,), (13,), (5,)),
            Call(((6,), (), ()), (
                ((7,), (13,), (8,)), ((9, 10), (13,), ()), ((9,), (13,), (10, 11)), ((11,), (13,), (9,)),
            )),
        )),
    )),
    ((14,), (13,), (15,)),
)


class CompactRecipeTests(unittest.TestCase):
    def test_identity_projection_preserves_order_and_readonly_routes(self):
        # The read-only parameter sits between coordinates written by the same
        # component. A STOP on it must remain a proof of nontermination.
        raw = (((0,), (1,), (2,)),)
        pid, _ = encode(raw, limits=L0)
        plan = Pool().analyze(pid, L0)
        self.assertEqual(plan.routes, ((0, 0), None, (0, 2)))
        self.assertEqual(plan.parameters, (1,))
        self.assertEqual(plan.apply_d0((5, 1, 2)).indices, (0, 1, 2))
        self.assertEqual(plan.apply((5, 1, 2)), (0, 1, 7))
        self.assertEqual(plan.first_zero_until((5, 1, 2), 8, 1).status, 'NEVER')
        self.assertEqual(plan.first_zero((5, 1, 2), 0), 1)

    def test_trusted_component_construction_does_not_weaken_word_validation(self):
        from components import Word

        with self.assertRaises(ValueError):
            Word(Pool(), 5, 2, (((0,), (0,), (1,)),))
        with self.assertRaises(ValueError):
            Word(Pool(), 8, 3, ((1, ((0,), (), ())),
                                (0, ((0,), (), (1, 2))), (2, None)))

    def test_wide_guarded_identity_projection(self):
        raw = tuple(((i,), (300,), (i+1,)) for i in range(270))
        pid, _ = encode(raw, limits=L0)
        plan = Pool().analyze(pid, L0)
        self.assertEqual(plan.width, 272)
        self.assertEqual(plan.parameters, (1,))
        self.assertIsNone(plan.routes[1])
        self.assertEqual(plan.routes[-1], (0, 271))
        values = (5, 1)+(0,)*270
        expected = (0, 1)+(0,)*269+(5,)
        result = plan.apply_d0(values)
        self.assertEqual((result.indices, result.values), (tuple(range(272)), expected))
        self.assertEqual(plan.first_zero_until(values, 8, 1).status, 'NEVER')


def width(program):
    return 1+max((v for instruction in program for role in instruction for v in role),
                 default=-1)


def literal(program, values, steps=1):
    """One step means one complete original program, not one instruction."""
    result = list(map(int, values))
    for _ in range(steps):
        for sources, guards, targets in program:
            if not 1 <= len(sources) <= 2:
                raise ValueError("the L0 oracle accepts ordinary instructions only")
            if all(result[guard] > 0 for guard in guards):
                amount = min(result[source] for source in sources)
                for source in sources:
                    result[source] -= amount
                for target in targets:
                    result[target] += amount
    return tuple(result)


def mask_of(values):
    return sum(1 << i for i, value in enumerate(values) if value)


def solvable_flat(program):
    """Slow independent certificate shared with the standalone census oracle."""
    from census_l0 import current_family
    return current_family(program) != "pending"


def remap(values, labels):
    return tuple(int(values[original]) for original, _ in
                 sorted(labels.items(), key=lambda pair: pair[1]))


def normalized(raw, limits=L0):
    number, labels = encode(raw, limits=limits)
    return number, decode(number, limits=limits), labels


@dataclass(frozen=True)
class OracleComponent:
    owned: tuple
    parameters: tuple
    variables: tuple
    instruction_indices: tuple
    program: tuple
    local_to_global: tuple
    deltas: int


def connectivity(program):
    """Return the exact independent write blocks with readonly parameters."""
    written = {v for sources, _, targets in program for v in sources+targets}
    readonly = tuple(v for v in range(width(program)) if v not in written)
    adjacency = {v: set() for v in written}
    for sources, guards, targets in program:
        vertices = sources+targets+tuple(g for g in guards if g in written)
        for a, b in product(vertices, repeat=2):
            adjacency[a].add(b)
    remaining, groups = set(written), []
    while remaining:
        frontier, group = [min(remaining)], set()
        while frontier:
            vertex = frontier.pop()
            if vertex not in group:
                group.add(vertex)
                frontier.extend(adjacency[vertex]-group)
        remaining.difference_update(group)
        groups.append(tuple(sorted(group)))
    components = []
    for owned in groups:
        indices = tuple(i for i, instruction in enumerate(program)
                        if instruction[0][0] in owned)
        parameters = tuple(sorted({g for i in indices for g in program[i][1]
                                   if g not in written}))
        names = {}
        for i in indices:
            for role in program[i]:
                for variable in role:
                    if variable not in names:
                        names[variable] = len(names)
        local = tuple(tuple(tuple(sorted(names[v] for v in role))
                            for role in program[i]) for i in indices)
        components.append(OracleComponent(owned, parameters,
            tuple(sorted(owned+parameters)), indices, local, tuple(names),
            sum(len(program[i][0]) == 2 for i in indices)))
    return tuple(components), readonly


def project(values, local_to_global):
    return tuple(values[v] for v in local_to_global)


def composed_literal(program, values, steps):
    output = list(values)
    components, _ = connectivity(program)
    for component in components:
        result = literal(component.program, project(values, component.local_to_global), steps)
        for local, global_ in enumerate(component.local_to_global):
            if global_ in component.owned:
                output[global_] = result[local]
    return tuple(output)


def partial_literal(program, values, steps):
    """Exact known values; None denotes unimplemented delta-owned outputs."""
    if not steps:
        return tuple(values), (1 << len(values))-1
    components, readonly = connectivity(program)
    result, known = [None]*len(values), 0
    for variable in readonly:
        result[variable], known = values[variable], known | (1 << variable)
    for component in components:
        if component.deltas:
            continue
        output = literal(component.program, project(values, component.local_to_global), steps)
        for local, global_ in enumerate(component.local_to_global):
            if global_ in component.owned:
                result[global_], known = output[local], known | (1 << global_)
    return tuple(result), known


def d0_first_zero(program, values, variable):
    """Use finite Boolean orbits only inside a certified D0 component."""
    if not values[variable]:
        return 0
    components, readonly = connectivity(program)
    if variable in readonly:
        return None
    owner = next(c for c in components if variable in c.owned)
    if owner.deltas:
        raise ValueError("the independent first-zero oracle leaves deltas pending")
    local = owner.local_to_global.index(variable)
    current = tuple(int(v > 0) for v in project(values, owner.local_to_global))
    seen, time = set(), 0
    while current not in seen:
        if not current[local]:
            return time
        seen.add(current)
        current = tuple(int(v > 0) for v in literal(owner.program, current))
        time += 1
    return None


def sample_programs():
    for number in range(1, 601):
        program = decode(number, limits=L0)
        if width(program) <= 6:
            yield number, program
    rng = random.Random(534129)
    for size in range(2, 9):
        for length in (2, 5, 12):
            for _ in range(3):
                raw = []
                for _ in range(length):
                    source_count = rng.randrange(1, min(2, size)+1)
                    guard_count = rng.randrange(min(2, size-source_count)+1)
                    target_count = rng.randrange(min(2, size-source_count-guard_count)+1)
                    variables = rng.sample(range(size), source_count+guard_count+target_count)
                    cut = source_count+guard_count
                    raw.append((tuple(variables[:source_count]), tuple(variables[source_count:cut]),
                                tuple(variables[cut:])))
                number, program, _ = normalized(raw)
                yield number, program


def sample_values(size, seed):
    if size <= 4:
        yield from product((0, 1, 2), repeat=size)
        return
    rng = random.Random(seed)
    yield (0,)*size
    yield (1,)*size
    for _ in range(10):
        yield tuple(rng.randrange(5) for _ in range(size))


def tree_rows(program):
    stack = [iter(program)]
    while stack:
        try:
            node = next(stack[-1])
        except StopIteration:
            stack.pop()
            continue
        if isinstance(node, Call):
            yield node.header
            stack.append(iter(node.body))
        else:
            yield node


def tree_layout(program):
    """A top-level CALL is an indivisible unit containing its descendants."""
    rows = tuple(tree_rows(program))
    size = 1+max(v for row in rows for role in row for v in role)
    written = {v for sources, _, targets in rows for v in sources+targets}
    adjacency = {v: set() for v in written}
    units = []
    for node in program:
        touched = {v for row in tree_rows((node,)) for role in row for v in role}
        mutable = touched & written
        for a, b in product(mutable, repeat=2):
            adjacency[a].add(b)
        units.append((node, mutable))
    remaining, groups = set(written), []
    while remaining:
        todo, group = [min(remaining)], set()
        while todo:
            vertex = todo.pop()
            if vertex not in group:
                group.add(vertex)
                todo.extend(adjacency[vertex]-group)
        remaining.difference_update(group)
        nodes = tuple(node for node, mutable in units if mutable & group)
        family = ("call" if any(isinstance(node, Call) for node in nodes) else
                  "delta" if any(len(row[0]) == 2 for row in nodes) else "D0")
        groups.append((tuple(sorted(group)), family, nodes))
    return tuple(groups), tuple(v for v in range(size) if v not in written)


def rename_tree(program, names):
    def row(instruction):
        return tuple(tuple(names[v] for v in role) for role in instruction)
    return tuple(Call(row(node.header), rename_tree(node.body, names))
                 if isinstance(node, Call) else row(node) for node in program)


def expand_projection(result):
    output = [None]*result.width
    for variable, value in zip(result.indices, result.values):
        output[variable] = int(value)
    return tuple(output)


def analyzed(pool, raw, limits=L0):
    number, program, labels = normalized(raw, limits)
    return pool.analyze(number, limits=limits), program, labels


class L0ComponentTests(unittest.TestCase):
    def test_cold_d0_date_stops_at_horizon_and_needs_no_numeric_plan(self):
        chain = (((1,), (), (2,)), ((0,), (), (1,)))
        guarded = (((0,), (2,), (1,)), ((1,), (), (0,)))
        pool = Pool()
        for word, values, stop, horizon, expected in (
            (chain, (7, 5, 1), 1, 1, ('UP_TO', 1)),
            (chain, (7, 5, 1), 1, 2, ('FOUND', 2)),
            (guarded, (3, 5, 1), 0, 1 << 120, ('NEVER', None)),
            (guarded, (3, 5, 1), 1, 1, ('FOUND', 1)),
        ):
            pid, names = encode(word, limits=L0)
            result = pool.analyze(pid, L0).first_zero_until(remap(values, names), horizon, names[stop])
            self.assertEqual((result.status, result.steps if result.status != 'NEVER' else None), expected)
        self.assertEqual(pool.stats()['matrices'], 0)
        self.assertEqual(pool.stats()['generic_plans'], 0)

    @classmethod
    def setUpClass(cls):
        global Pending
        from components import Pending

    def assert_layout(self, plan, program):
        expected, parameters = connectivity(program)
        self.assertEqual(plan.width, width(program))
        self.assertEqual(tuple(plan.parameters), parameters)
        # This independent predicate describes the legacy sufficient coverage.
        # New certified families may resolve more; their numeric semantics are
        # checked against literal execution in the dedicated extension suites.
        if all(solvable_flat(part.program) for part in expected):
            self.assertTrue(plan.complete)
        self.assertEqual(len(plan.parts), len(expected))
        owners = [None]*plan.width
        for index, (part, wanted) in enumerate(zip(plan.parts, expected)):
            names = tuple(part.local_to_global)
            self.assertEqual(set(names), set(wanted.variables))
            self.assertEqual(len(names), len(set(names)))
            self.assertEqual(part.word.width, len(names))
            self.assertEqual(tuple(sorted(part.owned)), wanted.owned)
            self.assertEqual(tuple(sorted(names[i] for i in part.word.owned)), wanted.owned)
            self.assertEqual(tuple(sorted(names[i] for i in part.word.parameters)), wanted.parameters)
            self.assertEqual(part.word.deltas, wanted.deltas)
            self.assertEqual(part.word.calls, 0)
            self.assertEqual(part.family, "delta" if wanted.deltas else "D0")
            lifted = tuple(tuple(frozenset(names[v] for v in role) for role in row)
                           for row in part.word.program)
            original = tuple(tuple(frozenset(role) for role in program[i])
                             for i in wanted.instruction_indices)
            self.assertEqual(lifted, original)
            for local, global_ in enumerate(names):
                if global_ in wanted.owned:
                    self.assertIsNone(owners[global_])
                    owners[global_] = (index, local)
        self.assertEqual(tuple(plan.routes), tuple(owners))

    def test_layout_and_partial_values_against_independent_oracles(self):
        pool = Pool()
        for number, program in sample_programs():
            plan = pool.analyze(number, limits=L0)
            self.assert_layout(plan, program)
            self.assertIs(pool.analyze(number, limits=L0), plan)
            for values in sample_values(plan.width, number):
                for steps in (0, 1, 2, 5):
                    with self.subTest(pid=number, values=values, steps=steps):
                        expected, known = partial_literal(program, values, steps)
                        result = plan.apply_d0(values, steps)
                        self.assertEqual(expand_projection(result), expected)
                        self.assertEqual(tuple(result.indices), tuple(i for i in range(plan.width)
                                                                     if known & (1 << i)))
                        self.assertEqual((result.known_mask, result.width, result.steps, result.complete),
                                         (known, plan.width, steps, known == (1 << plan.width)-1))
                        full = literal(program, values, steps)
                        self.assertTrue(all(expected[i] == full[i] for i in result.indices))
                        if plan.complete or not steps:
                            self.assertEqual(tuple(plan.apply(values, steps)), full)

    def test_late_writes_and_shared_readonly_parameters(self):
        for raw, count, complete in ((LATE_GUARD_RAW, 1, True),
                                     (READONLY_RAW, 2, False),
                                     (DELTA_MASK_RAW, 1, True)):
            plan, program, _ = analyzed(Pool(), raw)
            self.assert_layout(plan, program)
            self.assertEqual((len(plan.parts), plan.complete), (count, complete))
        plan, _, labels = analyzed(Pool(), READONLY_RAW)
        self.assertEqual(tuple(plan.parameters), (labels[2],))
        self.assertTrue(all(labels[2] in part.local_to_global for part in plan.parts))
        self.assertIsNone(plan.routes[labels[2]])

    def test_delta_outputs_are_not_a_function_of_the_input_mask(self):
        plan, program, _ = analyzed(Pool(), DELTA_MASK_RAW)
        a, b = (1, 1, 0), (1, 2, 0)
        self.assertEqual(mask_of(a), mask_of(b))
        self.assertNotEqual(mask_of(literal(program, a)), mask_of(literal(program, b)))
        for values in (a, b):
            result = plan.apply_d0(values, 1)
            self.assertEqual(tuple(result.indices), ())
            self.assertFalse(result.complete)
            self.assertEqual(plan.apply(values, 1), literal(program, values, 1))
            self.assertTrue(plan.parts[0].word.supported)
            with self.assertRaises(Pending):
                plan.mask_after(mask_of(values), 1)

    def test_pending_preflight_and_zero_time_never_prepare_other_parts(self):
        pool = Pool()
        plan, program, labels = analyzed(pool, MIXED_RAW)
        values = remap((5, 0, 9, 4, 2, 0, 1), labels)
        before = pool.stats()
        prepared = tuple(part.word.prepared for part in plan.parts)
        for part in plan.parts:
            if part.word.kind != 5:
                self.assertIsNone(part.word.prepared)
        self.assertEqual(tuple(plan.apply(values, 0)), values)
        zero = plan.apply_d0(values, 0)
        self.assertTrue(zero.complete)
        self.assertEqual(zero.known_mask, (1 << plan.width)-1)
        self.assertFalse(plan.complete)
        delta_variable = labels[2]
        with self.assertRaises(Pending):
            plan.first_zero(values, delta_variable)
        event = plan.evaluate(values, 0, stop_variable=delta_variable)
        self.assertEqual((event.values, event.steps, event.first_zero, event.terminated),
                         (values, 0, None, False))
        for name in ("matrices", "nodes", "successor_computations", "matrix_products"):
            self.assertEqual(pool.stats()[name], before[name], name)
        self.assertTrue(all(part.word.prepared is old for part, old in zip(plan.parts, prepared)))
        self.assertTrue(plan.available)
        self.assertEqual(plan.apply(values, 31), literal(program, values, 31))

    def test_pending_one_pass_observes_only_the_original_boundary(self):
        from unittest.mock import patch
        from l0_generic import one_pass
        from test_hierarchy import literal_hierarchy

        first = ((0, 1), (8,), (2,))
        tail = (((0,), (), (1, 2)), ((2,), (), (0,)))
        call = Call(((3,), (), (4,)), (
            ((5,), (8,), (6,)), ((7,), (), (5,)), ((6,), (), (7,)),
        ))
        flat = (first, ((3,), (), (4,)), *tail)
        tree = (first, call, *tail)
        initial = (5, 9, 8, 2, 11, 9, 0, 0, 1)
        for raw, limits in ((flat, L0), (tree, Limits())):
            with self.subTest(hierarchy=raw is tree):
                pool = Pool()
                analysis, program, names = analyzed(pool, raw, limits=limits)
                values = remap(initial, names)
                owner = analysis.parts[analysis.routes[names[0]][0]].word
                self.assertFalse(owner.supported)
                calls = []

                def counted(rows, state):
                    if rows is owner.program:
                        calls.append(1)
                    return one_pass(rows, state)

                with patch('l0_generic.one_pass', side_effect=counted):
                    expected = literal_hierarchy(program, values, 1)[0]
                    self.assertEqual(analysis.apply(values, 1), expected)
                    self.assertEqual(len(calls), 1)
                    for old in ((0, 2, 3, 5, 6) if raw is tree else (0, 2, 3)):
                        calls.clear()
                        stop = names[old]
                        expected = literal_hierarchy(program, values, 1, stop)
                        result = analysis.evaluate(values, 1, stop_variable=stop)
                        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                                         expected)
                        self.assertEqual(len(calls), bool(values[stop]))
                self.assertNotIn(owner, getattr(pool, '_l0_generic', {}))

    def test_one_pass_keeps_a_supported_stops_future_date(self):
        known = (((20,), (), (23,)), ((21,), (), (20,)),
                 ((22,), (), (21,)), ((23,), (), (22,)))
        raw = MIXED_RAW + known
        pool = Pool()
        analysis, program, names = analyzed(pool, raw)
        initial = {v: 1 for v in names}
        initial.update({20: 5, 21: 2, 22: 0, 23: 0})
        values = remap(initial, names)
        stop = names[20]
        self.assertFalse(analysis.complete)
        self.assertEqual(analysis.first_zero(values, stop), 2)
        result = analysis.evaluate(values, 1, stop_variable=stop)
        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                         (literal(program, values, 1), 1, 2, False))
        self.assertFalse(getattr(pool, '_l0_generic', {}))

    def test_initial_stop_and_readonly_never_are_exact_without_cooking(self):
        pool = Pool()
        plan, _, labels = analyzed(pool, MIXED_RAW)
        values = remap((5, 0, 0, 4, 2, 0, 1), labels)
        before = pool.stats()
        event = plan.evaluate(values, 10**100, stop_variable=labels[2])
        self.assertEqual((tuple(event.values), event.steps, event.first_zero, event.terminated),
                         (values, 0, 0, True))
        self.assertIsNone(plan.first_zero(values, labels[6]))
        self.assertEqual(plan.first_zero(values, labels[2]), 0)
        for name in ("matrices", "nodes", "successor_computations", "matrix_products"):
            self.assertEqual(pool.stats()[name], before[name], name)

    def test_zero_rows_keep_global_coordinates_and_stopping_routes(self):
        for raw in (ZERO_ROW_RAW, ERASE_RAW):
            plan, program, labels = analyzed(Pool(), raw)
            values = remap({0: 7, 1: 3, 10: 9, 11: 4, 12: 2}, labels)
            result = plan.apply_d0(values, 1)
            self.assertTrue(result.known_mask & (1 << labels[0]))
            self.assertEqual(expand_projection(result)[labels[0]], 0)
            self.assertEqual(tuple(plan.apply(values, 0)), values)
            self.assertEqual(plan.first_zero(values, labels[0]), 1)
            event = plan.evaluate(values, 0, stop_variable=labels[0])
            self.assertEqual((tuple(event.values), event.steps, event.first_zero, event.terminated),
                             (values, 0, 1, False))
            event = plan.evaluate(values, 2, stop_variable=labels[0])
            self.assertEqual((event.values, event.steps, event.first_zero, event.terminated),
                             (literal(program, values, 1), 1, 1, True))
            self.assert_layout(plan, program)

    def test_complete_components_share_the_clock_and_global_stop(self):
        plan, program, labels = analyzed(Pool(), ALL_D0_RAW)
        values = remap({0: 2, 1: 3, 2: 0, 10: 5, 11: 7, 12: 11, 13: 0}, labels)
        self.assertTrue(plan.complete)
        self.assertEqual(len(plan.parts), 2)
        # The two independent rotations have periods two and three.
        for steps in (0, 1, 2, 3, 5, 10**100, 10**100+1):
            expected = literal(program, values, steps % 6)
            self.assertEqual(tuple(plan.apply(values, steps)), expected)
            self.assertEqual(plan.mask_after(mask_of(values), steps), mask_of(expected))
        for variable in range(plan.width):
            first = d0_first_zero(program, values, variable)
            self.assertEqual(plan.first_zero(values, variable), first)
            for steps in (0, 1, 2, 7):
                actual = steps if first is None else min(steps, first)
                event = plan.evaluate(values, steps, stop_variable=variable)
                self.assertEqual((tuple(event.values), event.steps, event.first_zero, event.terminated),
                                 (literal(program, values, actual), actual, first,
                                  first is not None and first <= steps))

    def test_identical_words_share_prepared_engine_without_mixing_inputs(self):
        raw = tuple(row for base in (0, 10, 20, 30) for row in
                    (((base,), (99,), (base+2,)),
                     ((base+1,), (99,), (base,)),
                     ((base+2,), (99,), (base+1,))))
        pool = Pool()
        plan, program, labels = analyzed(pool, raw)
        original = {99: 1}
        for i, base in enumerate((0, 10, 20, 30)):
            original.update({base: 2+i, base+1: 7+i, base+2: 0})
        values = remap(original, labels)
        engines = [part.prepare() for part in plan.parts]
        self.assertTrue(all(engine is engines[0] for engine in engines))
        for steps in (1, 2, 7):
            self.assertEqual(tuple(plan.apply(values, steps)), literal(program, values, steps))

    def test_source_namespace_is_preserved_and_call_pid_is_not_reinterpreted(self):
        pool = Pool()
        canonical, flat = pool.analyze(19), pool.analyze(19, limits=L0)
        self.assertFalse(canonical.complete)
        self.assertEqual(canonical.parts[0].family, "call")
        self.assertTrue(flat.complete)
        self.assertIs(pool.analyze(19), canonical)
        self.assertIs(pool.analyze(19, limits=L0), flat)
        delta = pool.analyze(2, limits=L0)
        guarded = pool.analyze(2, limits=Limits(0, 0))
        self.assertTrue(delta.complete)
        self.assertEqual(delta.parts[0].family, "delta")
        self.assertTrue(guarded.complete)

    def test_equal_numeric_operators_deduplicate_only_equal_local_inputs(self):
        from unittest.mock import patch
        from d0 import D0
        # The distinct words erase the same single coordinate.  Repetition is
        # syntax here: the shared numeric zero operator is the reuse criterion.
        raw = tuple(((variable,), (), ()) for variable in range(64)
                    for _ in range(variable+1))
        plan, program, _ = analyzed(Pool(), raw)
        self.assertEqual(len({part.word for part in plan.parts}), 64)
        calls, original = [], D0._apply
        def counted(engine, values, steps=1):
            calls.append(tuple(values))
            return original(engine, values, steps)
        for values, wanted_calls in (((7,)*64, 1), (tuple(range(1, 65)), 64)):
            calls.clear()
            with patch.object(D0, "_apply", counted):
                self.assertEqual(tuple(plan.apply(values, 17)), literal(program, values, 1))
            self.assertEqual(len(calls), wanted_calls)

    def test_guarded_operators_do_not_merge_on_one_equal_leaf(self):
        from unittest.mock import patch
        from d0_guarded import GuardedD0
        plan, program, labels = analyzed(Pool(), DIVERGENT_GUARDS_RAW)
        values = remap({base+i: value for base in (0, 10)
                        for i, value in enumerate((2, 0, 0, 7, 0))}, labels)
        self.assertIsNot(plan.parts[0].word.prepared.flow, plan.parts[1].word.prepared.flow)
        local = (2, 0, 0, 7, 0)
        matrices = [part.prepare().matrix_for(mask_of(local)) for part in plan.parts]
        self.assertTrue((matrices[0] == matrices[1]).all())
        outputs = [part.prepare().apply(local, 3) for part in plan.parts]
        self.assertNotEqual(outputs[0], outputs[1])
        calls, original = [], GuardedD0._apply
        def counted(engine, values, steps=1):
            calls.append(engine.flow)
            return original(engine, values, steps)
        with patch.object(GuardedD0, "_apply", counted):
            self.assertEqual(tuple(plan.apply(values, 17)), literal(program, values, 17))
        self.assertEqual(len(calls), 2)

    def test_calls_join_all_descendant_writes_but_keep_other_d0_blocks(self):
        pool = Pool()
        number, program, labels = normalized(TREE_RAW, limits=None)
        plan = pool.analyze(number)
        groups, parameters = tree_layout(program)
        self.assertEqual(tuple(plan.parameters), parameters)
        self.assertEqual(tuple((tuple(sorted(part.owned)), part.family) for part in plan.parts),
                         tuple((owned, family) for owned, family, _ in groups))
        self.assertFalse(plan.complete)
        values = remap({v: (1 if v == 13 else v+2) for v in labels}, labels)
        result = plan.apply_d0(values, 3)
        expected = list(values)
        known = set(parameters)
        for owned, family, nodes in groups:
            if family == "D0":
                output = literal(nodes, values, 3)
                for v in owned:
                    expected[v] = output[v]
                known.update(owned)
        self.assertEqual(tuple(result.indices), tuple(sorted(known)))
        self.assertEqual(tuple(result.values), tuple(expected[v] for v in sorted(known)))
        from test_hierarchy import literal_hierarchy
        self.assertTrue(plan.available)
        self.assertEqual(plan.apply(values, 1), literal_hierarchy(program, values, 1)[0])
        call = next(part for part in plan.parts if part.family == "call")
        self.assertGreaterEqual(call.word.calls, 3)
        with self.assertRaises(Pending):
            call.prepare()

    def test_explicit_child_analysis_projects_three_levels_with_its_own_clock(self):
        pool = Pool()
        number, current_program, labels = normalized(TREE_RAW, limits=None)
        current = pool.analyze(number)
        original = {v: (1 if v == 13 else v+2) for v in labels}
        original[0] = 0  # Explicit body inspection does not execute its caller.
        values = remap(original, labels)
        for depth in range(3):
            index = next(i for i, part in enumerate(current.parts) if part.family == "call")
            node = next(node for node in current_program if isinstance(node, Call))
            child = current.child(index, 0)
            self.assertEqual(tuple(tuple(role) for role in child.header), node.header)
            names = tuple(child.local_to_global)
            body_variables = {v for row in tree_rows(node.body) for role in row for v in role}
            self.assertEqual(set(names), body_variables)
            self.assertEqual(tuple(child.project(values)), project(values, names))
            self.assertIs(current.child(index, 0).analysis.recipe, child.analysis.recipe)
            values = tuple(child.project(values))
            current_program = rename_tree(node.body, {v: i for i, v in enumerate(names)})
            current = child.analysis
            self.assertEqual(current.width, len(names))
        self.assert_layout(current, current_program)
        self.assertFalse(current.complete)
        for body_steps in (0, 1, 2, 7):
            expected, known = partial_literal(current_program, values, body_steps)
            result = current.apply_d0(values, body_steps)
            self.assertEqual(expand_projection(result), expected)
            self.assertEqual(result.known_mask, known)

    def test_child_mutable_guard_writes_join_its_body_components(self):
        raw = (Call(((0,), (), ()), (
            ((1,), (3,), (2,)), ((4, 5), (), (3,)),
        )), ((6,), (), (7,)))
        number, _, _ = normalized(raw, limits=None)
        plan = Pool().analyze(number)
        index = next(i for i, part in enumerate(plan.parts) if part.family == "call")
        body = plan.child(index, 0).analysis
        self.assertEqual(len(body.parts), 1)
        self.assertEqual(body.parts[0].family, "delta")
        self.assertTrue(body.complete)

    def test_direct_call_index_skips_nested_calls_and_shared_parameters_scatter_once(self):
        raw = (Call(((0,), (), ()), (
                    ((2,), (99,), (3,)),
                    Call(((4,), (), ()), (((6,), (), (7,)),)),
                )),
               Call(((10,), (), ()), (((3,), (99,), (11,)),)),
               ((20,), (99,), (21,)))
        number, program, _ = normalized(raw, limits=None)
        plan = Pool().analyze(number)
        index = next(i for i, part in enumerate(plan.parts) if part.family == "call")
        self.assertEqual(len(plan.parts[index].word.call_spans), 2)
        child = plan.child(index, 1)
        self.assertEqual(child.header, program[1].header)
        expected = {v for row in tree_rows(program[1].body) for role in row for v in role}
        self.assertEqual(set(child.local_to_global), expected)
        values = tuple(range(1, plan.width+1))
        local = child.project(values)
        body = rename_tree(program[1].body, {v: i for i, v in enumerate(child.local_to_global)})
        self.assertEqual(child.analysis.apply(local, 3), literal(body, local, 3))

    def test_large_projection_known_mask_is_not_nonzero_mask(self):
        raw = tuple(((3*i,), (999,), (3*i+1,)) for i in range(40)) + (
            ((300, 301), (999,), (302,)),)
        plan, program, labels = analyzed(Pool(), raw)
        self.assertGreater(plan.width, 64)
        values = (0,)*plan.width
        result = plan.apply_d0(values, 10**80)
        expected, known = partial_literal(program, values, 1)
        self.assertEqual(expand_projection(result), expected)
        self.assertEqual(result.known_mask, known)
        self.assertGreater(result.known_mask, 1 << 64)
        self.assertEqual(result.values, (0,)*len(result.indices))
        self.assertEqual(plan.apply_d0(values, 0).known_mask, (1 << plan.width)-1)

    def test_validation_precedes_zero_time_and_pending_shortcuts(self):
        plan, _, _ = analyzed(Pool(), MIXED_RAW)
        values = (1,)*plan.width
        for invalid in (-1, True, 1.0):
            for operation in (plan.apply, plan.apply_d0):
                with self.assertRaises((TypeError, ValueError)):
                    operation(values, invalid)
        for invalid in ((-1,)+values[1:], (True,)+values[1:], (1.0,)+values[1:], values[:-1]):
            for operation in (plan.apply, plan.apply_d0):
                with self.assertRaises((TypeError, ValueError)):
                    operation(invalid, 0)
        for variable in (-1, True, 1.0, plan.width):
            with self.assertRaises((TypeError, ValueError)):
                plan.evaluate(values, 0, stop_variable=variable)

    def test_invalid_cold_identity_input_does_not_prepare_word(self):
        for invalid in ((-1, 0), (True, 0), (1.0, 0), (1,)):
            for name in ("apply", "apply_d0"):
                pool = Pool()
                plan, _, _ = analyzed(pool, (((0,), (), (1,)),))
                self.assertIsNone(plan.parts[0].word.prepared)
                before = pool.stats()
                with self.assertRaises((TypeError, ValueError)):
                    getattr(plan, name)(invalid, 1)
                self.assertIsNone(plan.parts[0].word.prepared)
                self.assertEqual(pool.stats(), before)

    def test_idempotent_transfer_power_does_not_recompute_a_product(self):
        pool = Pool()
        plan, _, _ = analyzed(pool, (((0,), (), (1,)),))
        engine = plan.parts[0].prepare()
        before = pool.stats()
        for steps in (1, 31, 32, 10**100):
            self.assertEqual(engine.power_for(3, steps).tolist(), [[0, 0], [1, 1]])
        self.assertEqual(pool.stats()["matrix_products"], before["matrix_products"])
        self.assertEqual(pool.stats()["matrices"], before["matrices"])


class NativeL0ComponentTests(unittest.TestCase):
    def test_pending_short_state_reuses_original_rows_without_preparing_generic(self):
        from test_d0_sqlite import Native

        number, rows, names = normalized(MIXED_RAW)
        values = remap((5, 0, 2, 9, 8, 0, 1), names)
        args = ' '.join(map(str, (len(values), *values)))
        with Native() as native:
            identifier = native.request(f'analyze {number} 0 - - -')['id']
            for horizon in (4, 8, 16, 32):
                applied = native.request(f'applyl0 {identifier} {horizon} {args}')
                self.assertEqual(tuple(applied['values']), literal(rows, values, horizon))
            self.assertEqual(native.request('stats')['generic_plans'], 0)
            longer = native.request(f'applyl0 {identifier} 33 {args}')
            self.assertEqual(tuple(longer['values']), literal(rows, values, 33))

    def test_cold_one_pass_keeps_future_stop_and_promotes_for_long_queries(self):
        from test_d0_sqlite import Native

        # Reverse instruction order moves the first value one coordinate per
        # pass. An initially occupied third coordinate hits zero at step two.
        raw = tuple(((source,), (), (source+1,)) for source in range(7, -1, -1))
        number, rows, names = normalized(raw)
        values = remap((1 << 100, 5, 6, 0, 0, 0, 0, 0, 0), names)
        args = ' '.join(map(str, (len(values), *values)))
        with Native() as native:
            identifier = native.request(f'analyze {number} 0 - - -')['id']
            first = native.request(f'applyl0 {identifier} 1 {args}')
            self.assertEqual(tuple(first['values']), literal(rows, values))
            self.assertEqual(native.request('stats')['matrices'], 0)
            stop = names[1]
            self.assertEqual(native.request(f'firstzerountil {identifier} 1 {stop} {args}'),
                             {'status': 'UP_TO', 'steps': 1})
            at_one = native.request(f'evaluatel0 {identifier} 1 {stop} {args}')
            self.assertEqual((tuple(at_one['values']), at_one['steps'], at_one['first_zero'],
                              at_one['terminated']), (literal(rows, values), 1, 2, False))
            self.assertEqual(tuple(native.request(f'applyl0 {identifier} 16 {args}')['values']),
                             literal(rows, values, 16))
            self.assertGreater(native.request('stats')['matrices'], 0)

    def test_pending_one_pass_and_stop_do_not_cook_a_generic_plan(self):
        from test_d0_sqlite import Native

        number, rows, names = normalized(MIXED_RAW)
        with Native() as native:
            identifier = native.request(f'analyze {number} 0 - - -')['id']
            for initial in ((5, 0, 2, 9, 8, 0, 1), (5, 0, 9, 2, 8, 0, 1), (5, 0, 0, 2, 8, 0, 1)):
                values = remap(initial, names)
                arguments = ' '.join(map(str, (len(values), *values)))
                expected = literal(rows, values)
                applied = native.request(f'applyl0 {identifier} 1 {arguments}')
                self.assertEqual(tuple(applied['values']), expected)
                for stop in (names[2], names[3]):
                    first = 0 if not values[stop] else 1 if not expected[stop] else None
                    result = native.request(f'evaluatel0 {identifier} 1 {stop} {arguments}')
                    self.assertEqual((tuple(result['values']), result['steps'], result['first_zero'], result['terminated']),
                                     (values if first == 0 else expected, 0 if first == 0 else 1,
                                      first, first is not None))
            self.assertEqual(native.request('stats')['generic_plans'], 0)

    def test_equal_starting_leaf_does_not_merge_distinct_guarded_futures(self):
        from test_d0_sqlite import Native
        number, program, labels = normalized(DIVERGENT_GUARDS_RAW)
        values = remap({base+i: value for base in (0, 10)
                        for i, value in enumerate((2, 0, 0, 7, 0))}, labels)
        with Native() as native:
            meta = native.request(f"analyze {number} 0 - - -")
            for steps in (1, 2, 3, 7):
                result = native.request(f"applyl0 {meta['id']} {steps} {len(values)} "+
                                        " ".join(map(str, values)))
                self.assertEqual(tuple(result["values"]), literal(program, values, steps))

    def test_repeated_operators_do_not_mix_one_different_component_input(self):
        from test_d0_sqlite import Native
        for guarded in (False, True):
            raw = tuple(row for base in (0, 10, 20, 30) for row in (
                ((base,), (99,) if guarded else (), (base+2,)),
                ((base+1,), (99,) if guarded else (), (base,)),
                ((base+2,), (99,) if guarded else (), (base+1,))))
            number, program, labels = normalized(raw)
            original = {99: 1} if guarded else {}
            for base in (0, 10, 20, 30):
                original.update({base: 9 if base == 30 else 2,
                                 base+1: 1 if base == 30 else 7, base+2: 0})
            values = remap(original, labels)
            with Native() as native:
                meta = native.request(f"analyze {number} 0 - - -")
                for steps in (1, 2, 7):
                    result = native.request(f"applyl0 {meta['id']} {steps} {len(values)} "+
                                            " ".join(map(str, values)))
                    self.assertEqual(tuple(result["values"]), literal(program, values, steps))

    def test_large_partial_projection_keeps_zero_values_and_high_coordinates(self):
        from test_d0_sqlite import Native
        raw = tuple(((3*i,), (999,), (3*i+1,)) for i in range(40)) + (
            ((300, 301), (999,), (302,)),)
        number, program, _ = normalized(raw)
        values = (0,)*width(program)
        expected, known = partial_literal(program, values, 1)
        with Native() as native:
            meta = native.request(f"analyze {number} 0 - - -")
            result = native.request(f"applyd0 {meta['id']} {10**80} {len(values)} "+
                                    " ".join(map(str, values)))
            actual = [None]*len(values)
            for i, value in zip(result["indices"], result["values"]):
                actual[i] = value
            self.assertEqual(tuple(actual), expected)
            self.assertEqual(sum(1 << i for i in result["indices"]), known)
            self.assertGreater(max(result["indices"]), 64)
            self.assertFalse(result["complete"])

    def test_second_direct_call_skips_the_first_calls_descendants(self):
        from test_d0_sqlite import Native
        raw = (Call(((0,), (), ()), (
                    ((2,), (99,), (3,)),
                    Call(((4,), (), ()), (((6,), (), (7,)),)),
                )),
               Call(((10,), (), ()), (((3,), (99,), (11,)),)))
        number, program, _ = normalized(raw, limits=None)
        with Native() as native:
            meta = native.request(f"analyze {number}")
            index = next(i for i, part in enumerate(meta["parts"]) if part["family"] == "call")
            child = native.request(f"child {meta['id']} {index} 1")
            self.assertEqual(tuple(tuple(role) for role in child["header"]), program[1].header)
            self.assertEqual(set(child["map"]), {v for row in tree_rows(program[1].body)
                                               for role in row for v in role})

    def test_layout_and_partial_values_against_independent_oracles(self):
        from test_d0_sqlite import Native
        with Native() as native:
            for index, (number, program) in enumerate(sample_programs()):
                if index % 7:
                    continue
                meta = native.request(f"analyze {number} 0 - - -")
                expected, readonly = connectivity(program)
                self.assertEqual(meta["width"], width(program))
                self.assertEqual(tuple(meta["readonly"]), readonly)
                if all(solvable_flat(part.program) for part in expected):
                    self.assertTrue(meta["complete"])
                self.assertEqual(len(meta["parts"]), len(expected))
                for part, wanted in zip(meta["parts"], expected):
                    self.assertEqual(tuple(sorted(part["owned"])), wanted.owned)
                    self.assertEqual(tuple(sorted(part["parameters"])), wanted.parameters)
                    self.assertEqual(set(part["map"]), set(wanted.variables))
                    self.assertEqual(part["family"], "delta" if wanted.deltas else "D0")
                identifier = meta["id"]
                values = next(v for v in sample_values(meta["width"], number)
                              if any(v))
                for steps in (0, 1, 5):
                    expected, known = partial_literal(program, values, steps)
                    result = native.request(f"applyd0 {identifier} {steps} {len(values)} "+
                                            " ".join(map(str, values)))
                    actual = [None]*meta["width"]
                    for variable, value in zip(result["indices"], result["values"]):
                        actual[variable] = value
                    self.assertEqual(tuple(actual), expected)
                    self.assertEqual((result["steps"], result["width"], result["complete"]),
                                     (steps, meta["width"], known == (1 << meta["width"])-1))
                    if meta["complete"] or not steps:
                        whole = native.request(f"applyl0 {identifier} {steps} {len(values)} "+
                                               " ".join(map(str, values)))
                        self.assertEqual(tuple(whole["values"]), literal(program, values, steps))

    def test_global_clock_and_stopping_routes(self):
        from test_d0_sqlite import Native
        number, program, labels = normalized(ALL_D0_RAW)
        values = remap({0: 2, 1: 3, 2: 0, 10: 5, 11: 7, 12: 11, 13: 0}, labels)
        with Native() as native:
            meta = native.request(f"analyze {number} 0 - - -")
            identifier = meta["id"]
            for steps in (0, 1, 2, 5, 10**100+1):
                output = native.request(f"applyl0 {identifier} {steps} {len(values)} "+
                                        " ".join(map(str, values)))
                self.assertEqual(tuple(output["values"]), literal(program, values, steps % 6))
                self.assertEqual(native.request(f"maskl0 {identifier} {mask_of(values)} {steps}")["mask"],
                                 mask_of(literal(program, values, steps % 6)))
            for variable in range(len(values)):
                first = d0_first_zero(program, values, variable)
                self.assertEqual(native.request(f"firstzerol0 {identifier} {mask_of(values)} {variable}")["step"], first)
                for steps in (0, 1, 7):
                    actual = steps if first is None else min(steps, first)
                    result = native.request(f"evaluatel0 {identifier} {steps} {variable} {len(values)} "+
                                            " ".join(map(str, values)))
                    self.assertEqual((tuple(result["values"]), result["steps"],
                                      result["first_zero"], result["terminated"]),
                                     (literal(program, values, actual), actual, first,
                                      first is not None and first <= steps))

    def test_explicit_children_preserve_three_levels_of_coordinate_maps(self):
        from test_d0_sqlite import Native
        number, current_program, labels = normalized(TREE_RAW, limits=None)
        original = {v: (1 if v == 13 else v+2) for v in labels}
        original[0] = 0
        values = remap(original, labels)
        with Native() as native:
            meta = native.request(f"analyze {number}")
            for _ in range(3):
                index = next(i for i, part in enumerate(meta["parts"]) if part["family"] == "call")
                node = next(node for node in current_program if isinstance(node, Call))
                child = native.request(f"child {meta['id']} {index} 0")
                self.assertEqual(tuple(tuple(role) for role in child["header"]), node.header)
                names = tuple(child["map"])
                self.assertEqual(set(names), {v for row in tree_rows(node.body) for role in row for v in role})
                values = project(values, names)
                current_program = rename_tree(node.body, {v: i for i, v in enumerate(names)})
                meta = child
            for steps in (0, 1, 7):
                expected, known = partial_literal(current_program, values, steps)
                result = native.request(f"applyd0 {meta['id']} {steps} {len(values)} "+
                                        " ".join(map(str, values)))
                actual = [None]*len(values)
                for i, v in zip(result["indices"], result["values"]):
                    actual[i] = v
                self.assertEqual(tuple(actual), expected)
                self.assertEqual(result["complete"], known == (1 << len(values))-1)

    def test_pending_errors_do_not_return_fabricated_whole_values(self):
        from test_d0_sqlite import Native
        number, program, labels = normalized(MIXED_RAW)
        values = remap((5, 0, 9, 4, 2, 0, 1), labels)
        with Native() as native:
            meta = native.request(f"analyze {number} 0 - - -")
            identifier = meta["id"]
            for command in (f"firstzerol0 {identifier} {mask_of(values)} {labels[2]}",):
                result = native.request(command, allow_error=True)
                self.assertTrue(isinstance(result, dict) and "error" in result, result)
            actual = native.request(f"applyl0 {identifier} 1 {len(values)} "+" ".join(map(str, values)))
            self.assertEqual(tuple(actual["values"]), literal(program, values, 1))
            actual = native.request(f"evaluatel0 {identifier} 0 {labels[2]} {len(values)} "+" ".join(map(str, values)))
            self.assertEqual(tuple(actual["values"]), values)
            self.assertEqual(actual["steps"], 0)
            self.assertFalse(actual["terminated"])
            self.assertIsNone(actual["first_zero"])
            actual = native.request(f"applyl0 {identifier} 0 {len(values)} "+" ".join(map(str, values)))
            self.assertEqual(tuple(actual["values"]), values)


if __name__ == "__main__":
    unittest.main()
