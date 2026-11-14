"""Independent original-cut checks for exact flat-word reductions."""
from itertools import product
from contextlib import closing
from pathlib import Path
import random
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from components import intern_word
from d0 import Pool
import d0_binary as binary
from reductions import inactive, spec
from test_nonrenewable import literal, step


EXCHANGE = (((0, 1), (), (2, 3)), ((2, 3), (), (0, 1)))
GUARDED = EXCHANGE+(((4,), (0,), (5,)),)
DEAD = (((0,), (), (1,)), ((0, 2), (), (3,)),
        ((1,), (), (0,)), ((3,), (), (2,)))


def word(pool, program):
    width = 1+max(v for row in program for role in row for v in role)
    return intern_word(pool, 6, width, program)


def first_zero(program, initial, variable):
    """Finite-state oracle for the conserving pair fixtures used below."""
    seen, values, time = set(), initial, 0
    while values not in seen:
        if not values[variable]:
            return time
        seen.add(values)
        values, time = step(program, values), time+1
    return None


class Reductions(unittest.TestCase):
    def test_pair_certificate_order_is_lexicographic(self):
        program = (((0, 3), (), (1, 2)), ((1, 2), (), (0, 3)))
        self.assertEqual(spec(program, 4).pairs, ((0, 3), (1, 2)))

    def test_pair_modes_and_original_first_zero(self):
        pool = Pool()
        source = word(pool, GUARDED)
        self.assertEqual(source._strategy, 'reduced')
        self.assertEqual(source._reduction.pairs, ((0, 1), (2, 3)))
        plan = source.solver()
        for pair_values in product(range(3), repeat=4):
            values = pair_values+(2, 3)
            for count in (0, 1, 2, 17):
                self.assertEqual(plan._apply(values, count), literal(GUARDED, values, count))
            for variable in range(6):
                self.assertEqual(plan._first_zero(values, variable),
                                 first_zero(GUARDED, values, variable))
        # Only the first pair is observed, through its first member. Negative
        # and equal differences produce the same guards; the second pair has
        # no guard observations at all. Exactly two recipes are needed.
        self.assertEqual(len(plan.modes), 2)
        self.assertEqual(source.program, GUARDED)

    def test_dead_cut_preserves_values_and_unused_coordinates(self):
        self.assertEqual(inactive(DEAD), (1,))
        source = word(Pool(), DEAD)
        self.assertEqual(source._strategy, 'reduced')
        for values in product(range(3), repeat=4):
            for count in (0, 1, 2, 19):
                self.assertEqual(source.solver()._apply(values, count), literal(DEAD, values, count))
            for variable in range(4):
                self.assertEqual(source.solver()._first_zero(values, variable),
                                 first_zero(DEAD, values, variable))

    def test_conditional_clear_is_not_a_guaranteed_zero(self):
        program = (((0,), (4,), (1,)), ((0, 2), (), (3,)),
                   ((1,), (), (0,)), ((3,), (), (2,)))
        self.assertEqual(inactive(program), ())
        self.assertIsNone(spec(program, 5))

    def test_deltas_do_not_create_individual_zero_facts(self):
        program = (((0, 1), (), (2,)), ((0, 3), (), (4,)))
        self.assertEqual(inactive(program), ())

    def test_random_dead_removal_preserves_every_input_pass(self):
        rng = random.Random(2026101911)
        removed = 0
        for _ in range(200):
            rows = []
            for __ in range(rng.randrange(2, 12)):
                names = list(range(6))
                rng.shuffle(names)
                ns, ng, nt = rng.randrange(1, 3), rng.randrange(3), rng.randrange(3)
                rows.append((tuple(sorted(names[:ns])), tuple(sorted(names[ns:ns+ng])),
                             tuple(sorted(names[ns+ng:ns+ng+nt]))))
            program = tuple(rows)
            dead = frozenset(inactive(program))
            removed += len(dead)
            live = tuple(row for pc, row in enumerate(program) if pc not in dead)
            for __ in range(6):
                values = tuple(rng.randrange(4) for v in range(6))
                count = rng.randrange(9)
                self.assertEqual(literal(live, values, count), literal(program, values, count))
        self.assertGreater(removed, 100)

    def test_consumption_or_production_asymmetry_prevents_pairing(self):
        examples = (EXCHANGE+(((0,), (), (4,)),),
                    EXCHANGE+(((4,), (), (0,)),))
        for program in examples:
            certificate = spec(program, 5)
            self.assertNotIn((0, 1), () if certificate is None else certificate.pairs)

    def test_random_pair_programs_match_literal(self):
        rng = random.Random(2026101907)
        # Extra rows preserve the synchronized core while moving ordinary
        # carriers and observing arbitrary pair members at their actual cuts.
        for _ in range(60):
            rows = list(EXCHANGE)
            for __ in range(rng.randrange(1, 7)):
                source = rng.choice((4, 5))
                target = 9-source
                guards = () if rng.randrange(3) == 0 else (rng.randrange(4),)
                rows.insert(rng.randrange(len(rows)+1), ((source,), guards, (target,)))
            program = tuple(rows)
            source = word(Pool(), program)
            for __ in range(8):
                values = tuple(rng.randrange(10) for v in range(6))
                count = rng.randrange(31)
                self.assertEqual(source.solver()._apply(values, count), literal(program, values, count))
                for variable in range(6):
                    self.assertEqual(source.solver()._first_zero(values, variable),
                                     first_zero(program, values, variable))


class ReductionSQLite(unittest.TestCase):
    def test_modes_and_learned_d0_survive_without_recompiling(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            path = Path(folder)/'reductions.sqlite'
            pool = Pool()
            source = word(pool, GUARDED)
            samples = ((9, 2, 1, 7, 4, 3), (2, 9, 7, 1, 4, 3), (2, 2, 1, 1, 4, 3))
            expected = tuple(source.solver()._apply(values, 10000) for values in samples)
            pool.save(path)
            with patch('components._split', side_effect=AssertionError('recompiled saved reduction')):
                restored = Pool(path)
                loaded = word(restored, GUARDED)
                self.assertEqual(tuple(loaded.solver()._apply(values, 10000) for values in samples), expected)
            self.assertEqual(restored.stats()['reduction_modes'], 2)
            restored.save(path)

    def test_rejects_corrupted_derived_recipe_or_pair_certificate(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            path = Path(folder)/'reductions.sqlite'
            pool = Pool()
            source = word(pool, GUARDED)
            source.solver()._apply((9, 2, 1, 7, 4, 3), 4)
            pool.save(path)
            with closing(sqlite3.connect(path)) as connection:
                owner, data = connection.execute('SELECT id,data FROM d0_objects WHERE kind=13').fetchone()
                identity = binary.tree_unpack(data)
                connection.execute('UPDATE d0_objects SET data=? WHERE id=?',
                                   (binary.tree_pack(identity[:2]+((0,), identity[3])), owner))
                connection.commit()
            with self.assertRaises(ValueError):
                Pool(path)


class ResourceRouting(unittest.TestCase):
    @staticmethod
    def clock(period=7):
        from test_nonrenewable import rotation
        positions = tuple(range(3, 3+period))
        program = (((0, 1), (positions[0],), (2,)), ((2,), (), (0,)))+rotation(positions, 3+period)
        return word(Pool(), program), positions

    def test_all_cycle_entries_share_one_array_and_populate_subroutes(self):
        source, positions = self.clock()
        plan = source.solver()
        resource = 1 << plan.resources[0]
        masks = tuple((1 << 0) | resource | (1 << v) for v in positions)
        first = plan._route(resource, masks[0])
        self.assertEqual(len(first[0]), 0)
        self.assertEqual(len(first[1]), len(positions))
        self.assertEqual(len(plan._routes), len(positions))
        self.assertEqual(len({id(node.cycle.states) for node in plan._routes.values()}), 1)
        common = None
        for mask in masks:
            prefix, cycle, terminal = plan._route(resource, mask)
            self.assertLess(len(prefix), len(positions))
            self.assertIsNone(terminal)
            self.assertEqual(cycle[0], min(masks))
            if common is None:
                common = tuple(cycle)
            self.assertEqual(tuple(cycle), common)
            expected = []
            current = mask
            for state in prefix:
                self.assertEqual(state, current)
                current = plan.edges[resource, current].next
            for _ in positions:
                expected.append(current)
                current = plan.edges[resource, current].next
            self.assertEqual(tuple(cycle), tuple(expected))
            self.assertEqual(hash(cycle), hash(tuple(expected)))
            self.assertEqual(cycle[1:-1], tuple(expected[1:-1]))
            self.assertEqual(cycle[::-1], tuple(expected[::-1]))
            # The exact same block can be looked up through restored tuple
            # keys or through a rotated shared view, without a copied array.
            result = plan._block(resource, cycle)
            self.assertIs(plan._block(resource, tuple(expected)), result)

    def test_bounded_route_does_not_leave_a_false_terminal(self):
        source, positions = self.clock()
        plan = source.solver()
        resource = 1 << plan.resources[0]
        mask = 1 | resource | (1 << positions[0])
        prefix, cycle, terminal = plan._route(resource, mask, limit=3)
        self.assertEqual(len(prefix), 3)
        self.assertFalse(cycle)
        self.assertEqual(len(plan.edges), 3)
        self.assertEqual(len(plan._routes), 0)
        self.assertIsNotNone(terminal)
        saved = tuple(prefix)
        full_prefix, full_cycle, terminal = plan._route(resource, mask)
        self.assertFalse(full_prefix)
        self.assertEqual(len(full_cycle), len(positions))
        self.assertIsNone(terminal)
        self.assertEqual(tuple(prefix), saved)
        self.assertEqual(prefix[1:], saved[1:])

    def test_transient_joins_reuse_the_existing_cycle_phase(self):
        source, positions = self.clock()
        plan = source.solver()
        active = 1 << plan.resources[0]
        plan._route(active, 1 | active | (1 << positions[0]))
        shared = next(iter(plan._routes.values())).cycle
        for carrier in (1 << 2, (1 << 0) | (1 << 2)):
            for at in positions:
                mask = carrier | active | (1 << at)
                prefix, cycle, terminal = plan._route(active, mask)
                self.assertGreaterEqual(len(prefix), 1)
                self.assertLessEqual(len(prefix), len(positions))
                self.assertEqual(prefix[0], mask)
                self.assertIsNone(terminal)
                self.assertIs(plan._routes[active, mask].cycle, shared)
                current = mask
                for state in prefix:
                    self.assertEqual(state, current)
                    current = plan.edges[active, current].next
                self.assertEqual(cycle[0], current)
                self.assertEqual(cycle[0], min(shared.states))
                self.assertEqual(len(cycle), len(positions))

    def test_barrier_suffixes_share_the_terminal_and_original_boundaries(self):
        source, positions = self.clock()
        program = source.program[:-len(positions)-1]+(((1,), (positions[0],), ()),)+source.program[-len(positions)-1:]
        source = word(Pool(), program)
        plan, active = source.solver(), 1 << 1
        for at in positions:
            mask = 1 | active | (1 << at)
            prefix, cycle, terminal = plan._route(active, mask)
            self.assertFalse(cycle)
            current = mask
            for state in prefix:
                self.assertEqual(state, current)
                self.assertIsNone(plan.edges[active, state].barrier)
                current = plan.edges[active, state].next
            self.assertEqual(terminal, current)
            self.assertIsNotNone(plan.edges[active, current].barrier)
        self.assertEqual(len({id(node.cycle) for node in plan._routes.values()}), 1)


class ResourceIntegrity(unittest.TestCase):
    def test_closed_repeated_block_is_not_a_minimal_cycle_on_native_load(self):
        from pid import Limits, encode
        from test_d0_sqlite import Native
        raw = (((0,), (), (1,)), ((1, 2), (), (0,)))
        limits = Limits(max_depth=0)
        number = encode(raw, limits=limits)[0]
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            path = Path(folder)/'double_cycle.sqlite3'
            pool = Pool()
            analysis = pool.analyze(number, limits)
            plan = analysis.parts[0].solver()
            active = 1 << plan.resources[0]
            mask = 1 | active
            plan._edge(active, mask)
            plan._block(active, (mask, mask))
            pool.save(path)
            # This is a valid two-turn operator, but the runtime orbit has
            # period one. Its operator must never be indexed as one turn.
            with Native() as native:
                native.request('load "'+path.as_posix()+'"')
                meta = native.request(f'analyze {number} 0 - - -')
                self.assertTrue(meta['complete'])
                for count in (3, 4, 9, 11, 1000):
                    result = native.request(f"applyl0 {meta['id']} {count} 3 1 0 10")
                    self.assertEqual(tuple(result['values']), literal(raw, (1, 0, 10), count))
                self.assertEqual(native.request(f"firstzeroknown {meta['id']} 2 3 1 0 10")['step'], 10)

    def test_rejects_wrong_edge_debit_barrier_chain_and_power(self):
        raw = (((0,), (), (1,)), ((1, 2), (), (0,)))
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            original = Path(folder)/'original.sqlite3'
            pool = Pool()
            plan = word(pool, raw).solver()
            self.assertEqual(plan._apply((1, 0, 1000), 11), literal(raw, (1, 0, 1000), 11))
            operator = next(op for op in pool._resource_ops.values() if any(op.b))
            operator.square(3)
            # Materialize a valid multi-turn block explicitly. Evaluators may
            # bypass singleton products without weakening snapshot validation.
            active = 1 << plan.resources[0]
            mask = 1 | active
            plan._edge(active, mask)
            plan._block(active, (mask, mask))
            pool.save(original)
            Pool(original)  # The complete valid square chain is accepted.
            for mode in ('debit', 'barrier', 'next', 'chain', 'power'):
                with self.subTest(mode=mode):
                    path = Path(folder)/(mode+'.sqlite3')
                    shutil.copyfile(original, path)
                    with closing(sqlite3.connect(path)) as connection:
                        if mode == 'debit':
                            owner, data = next((owner, data) for owner, data in connection.execute(
                                'SELECT id,data FROM d0_objects WHERE kind=15')
                                if any(binary.tree_unpack(data)[2]))
                            version, mid, rows = binary.tree_unpack(data)
                            changed = list(rows)
                            at = next(i for i, row in enumerate(rows) if row)
                            terms = list(rows[at])
                            terms[0] = terms[0][0], terms[0][1]+1
                            changed[at] = tuple(terms)
                            value = binary.tree_pack((version, mid, tuple(changed)))
                            connection.execute('UPDATE d0_objects SET data=?,hash=? WHERE id=?',
                                               (value, binary.fingerprint(value), owner))
                        elif mode in ('barrier', 'next'):
                            owner, key, data = connection.execute(
                                'SELECT owner,key,value FROM d0_entries WHERE slot=101 LIMIT 1').fetchone()
                            value = list(binary.tree_unpack(data))
                            value[2 if mode == 'barrier' else 1] ^= 1
                            connection.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=101 AND key=?',
                                               (binary.tree_pack(tuple(value)), owner, key))
                        elif mode == 'chain':
                            owner, key = next((owner, key) for owner, key in connection.execute(
                                'SELECT owner,key FROM d0_entries WHERE slot=103') if binary.tree_unpack(key)[1])
                            active, masks = binary.tree_unpack(key)
                            connection.execute('UPDATE d0_entries SET key=? WHERE owner=? AND slot=103 AND key=?',
                                               (binary.tree_pack((active, masks+(masks[-1] ^ 1,))), owner, key))
                        else:
                            owner, key = connection.execute(
                                'SELECT owner,key FROM d0_entries WHERE slot=102 LIMIT 1').fetchone()
                            connection.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=102 AND key=?',
                                               (binary.uint(owner), owner, key))
                        connection.commit()
                    with self.assertRaises(ValueError):
                        Pool(path)


if __name__ == '__main__':
    unittest.main()
