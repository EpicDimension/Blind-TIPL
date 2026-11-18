"""Independent original-cut checks for exact flat-word reductions."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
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
from native_test_paths import BUILD
from pid import Limits, encode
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
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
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
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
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


class ReturnQuotients(unittest.TestCase):
    limits = Limits(max_depth=0)
    original = 6104887861
    guarded = 18314773429
    child = 768965533
    initial = (11, 1, 2, 0, 3, 0)
    large = 1 << 96
    slow = 887145355039838406966167809732628245422440
    slow_input = (5119, 7868, 415, 9650, 4881, 2576, 9550, 6473, 7491,
                  4071, 1359, 6357, 80, 3221, 9826, 3732, 2661)
    guarded_slow = 2129148852095939334142578745434034379227234
    guarded_slow_input = (5119, 7868, 4881, 415, 9650, 2576, 9550, 6473, 7491,
                          4071, 1359, 6357, 80, 3221, 9826, 3732, 2661)

    def test_rejected_mode_proves_never_only_for_an_inactive_entry(self):
        from reductions import recognize_mode, return_quotient

        analysis = Pool().analyze(self.guarded_slow, self.limits)
        word = analysis.parts[0].word
        analysis.apply(self.guarded_slow_input, 2048)
        quotient = return_quotient(word)
        self.assertIsNotNone(quotient)
        fixed = (1,)+(0,)*16
        active = (1, 0, 1)+(0,)*14
        self.assertEqual(quotient._mode(fixed), quotient._mode(active))
        self.assertIsNone(recognize_mode(quotient, fixed))

        for date in (analysis.first_zero_global(fixed, 0),
                     analysis.first_zero_until(fixed, 256, 0)):
            self.assertEqual((date.status, date.steps, date.certificate),
                             ('NEVER', 0, 'inactive-return-entry'))
        self.assertEqual((analysis.first_zero_global(fixed, 1).status,
                          analysis.first_zero_until(fixed, 256, 1).steps), ('FOUND', 0))
        self.assertEqual(analysis.first_zero_until(active, 256, 2).status, 'FOUND')
        self.assertEqual(analysis.first_zero_until(active, 256, 2).steps, 1)

    def test_native_rejected_mode_proves_never_only_for_an_inactive_entry(self):
        from test_d0_sqlite import Native
        from test_hierarchy import native_query

        fixed = (1,)+(0,)*16
        active = (1, 0, 1)+(0,)*14
        with Native('--unbounded') as native:
            identifier = native.request(f'analyze {self.guarded_slow} 0 - - -')['id']
            native_query(native, 'applyl0', identifier, self.guarded_slow_input, 2048)
            text = ' '.join(map(str, (len(fixed), *fixed)))
            self.assertEqual(native.request(f'firstzeroglobal {identifier} 0 {text}'),
                             {'status': 'NEVER', 'steps': 0})
            self.assertEqual(native.request(f'firstzerountil {identifier} 256 0 {text}'),
                             {'status': 'NEVER', 'steps': 0})
            self.assertEqual(native.request(f'firstzeroglobal {identifier} 1 {text}'),
                             {'status': 'FOUND', 'steps': 0})
            text = ' '.join(map(str, (len(active), *active)))
            self.assertEqual(native.request(f'firstzerountil {identifier} 256 2 {text}'),
                             {'status': 'FOUND', 'steps': 1})

    def test_state_stop_and_sign_modes(self):
        from components import Pending
        from reductions import learn_return_quotient, recognize_mode, return_quotient

        pool = Pool()
        for pid in (self.original, self.guarded):
            analysis = pool.analyze(pid, self.limits)
            word = analysis.parts[0].word
            self.assertFalse(analysis.complete)
            with self.assertRaises(Pending):
                analysis.first_zero(self.initial, 1)
            for pair in ((7, 2), (2, 7), (3, 3)):
                values = (11, *pair, 1, 3, 1)
                expected = literal(word.program, values, 73)
                self.assertEqual(analysis.apply(values, 73), expected)
                for variable in range(6):
                    date = first_zero(word.program, values, variable)
                    actual = min(73, date) if date is not None else 73
                    with self.subTest(pid=pid, pair=pair, variable=variable):
                        result = analysis.evaluate(values, 73, stop_variable=variable)
                        self.assertEqual(result.values, literal(word.program, values, actual))
                        self.assertEqual((result.steps, result.first_zero, result.terminated),
                                         (actual, date, date is not None))
            self.assertFalse(analysis.complete)
            self.assertIsNone(return_quotient(word))
            learn_return_quotient(word)
            plan = return_quotient(word)
            for a, b in ((7, 2), (2, 7), (3, 3)):
                values = (11, a, b, 1, 3, 1)
                recognized = recognize_mode(plan, values)
                self.assertEqual(recognized is not None, pid == self.original or a > b)
                if recognized is not None:
                    self.assertEqual(plan._apply(values, 73), literal(word.program, values, 73))
        original = pool.analyze(self.original, self.limits)
        child = pool.analyze(self.child, self.limits)
        plan = pool._return_quotients[original.parts[0].word]
        self.assertIs(plan.modes[(0,)][0], child.recipe)
        guarded = pool.analyze(self.guarded, self.limits)
        # The positive residual removes the guard at every pass; the other
        # signs retain it and use the exact evaluator for the original word.
        modes = pool._return_quotients[guarded.parts[0].word].modes
        self.assertEqual(tuple(modes), ((1,), (0,)))
        self.assertIs(modes[(1,)][0], child.recipe)
        self.assertIsNone(modes[(0,)][0])
        self.assertEqual(original.apply(self.initial, self.large), (3, 0, 1, 9, 3, 0))
        self.assertEqual(original.first_zero_until(self.initial, self.large, 1).steps, 1)
        self.assertEqual(original.first_zero_global(self.initial, 2).status, 'NEVER')

        # An independent component is evaluated to the actual STOP date
        # of the quotient, with the original coordinates in the result.
        rows = original.parts[0].word.program+(((6,), (), (7,)),)
        pid, _ = encode(rows, limits=self.limits)
        grouped = pool.analyze(pid, self.limits)
        result = grouped.evaluate(self.initial+(9, 8), self.large, stop_variable=1)
        self.assertEqual(result.values, step(rows, self.initial+(9, 8)))

    def test_arms_after_generic_work_and_reuses_for_stop(self):
        from components import _run_pending
        from l0_generic import GenericPlan
        from reductions import return_quotient

        pool = Pool()
        analysis = pool.analyze(self.slow, self.limits)
        word = analysis.parts[0].word
        values, steps = self.slow_input, 2048
        self.assertFalse(analysis.complete)
        self.assertIsNone(return_quotient(word))
        state, dates = values, [None]*len(values)
        for index in range(1, steps+1):
            state = step(word.program, state)
            for v, value in enumerate(state):
                if not value and dates[v] is None:
                    dates[v] = index
        self.assertEqual(analysis.apply(values, steps), state)
        plan = return_quotient(word)
        self.assertIsNotNone(plan)
        self.assertEqual(plan.modes, {})
        with patch.object(GenericPlan, 'run', side_effect=AssertionError('generic fallback')):
            self.assertEqual(analysis.apply(values, steps), state)
            self.assertEqual(_run_pending(word, values, steps, stop=0).status, 'NEVER')
            self.assertEqual(_run_pending(word, values, steps).status, 'UP_TO')
            for variable, date in enumerate(dates):
                result = analysis.evaluate(values, steps, stop_variable=variable)
                actual = steps if date is None else date
                self.assertEqual(result.values, literal(word.program, values, actual))
                self.assertEqual((result.steps, result.first_zero, result.terminated),
                                 (actual, date, date is not None))
        self.assertTrue(plan.modes)

    def test_gmp_cross_reopen(self):
        from test_d0_sqlite import Native
        from test_hierarchy import native_query

        scope = f'{self.slow} 0 - - -'
        steps, values = 2048, self.slow_input
        with Native('--unbounded') as fresh:
            analysis = fresh.request(f'analyze {scope}')
            first = native_query(fresh, 'applyl0', analysis['id'], values, steps)
            before = fresh.request('stats')
            self.assertEqual(native_query(fresh, 'applyl0', analysis['id'], values, steps), first)
            after = fresh.request('stats')
            self.assertGreater(after['recipes'], before['recipes'])
            self.assertEqual(after['dynamic_queries'], before['dynamic_queries'])

        BUILD.mkdir(exist_ok=True)
        with (Native('--unbounded') as native,
              tempfile.TemporaryDirectory(dir=BUILD) as folder):
            path = Path(folder)/'return-quotient.sqlite'
            pool = Pool()
            root = pool.analyze(self.slow, self.limits)
            equivalent = root.apply(values, steps)
            self.assertEqual(root.apply(values, steps), equivalent)
            pool.save(path)
            self.assertEqual(native.request(f'loadselectedlearned 1 {scope} {path}')['loaded'], 1)
            info = native.request(f'analyze {scope}')
            self.assertFalse(info['complete'])
            for _ in range(2):
                result = native_query(native, 'applyl0', info['id'], values, steps)
                self.assertEqual(tuple(result['values']), equivalent)
            for stop in (1, 2):
                wanted = root.evaluate(values, steps, stop_variable=stop)
                result = native_query(native, 'evaluatel0', info['id'], values, steps, stop)
                self.assertEqual((tuple(result['values']), result['steps'], result['first_zero'],
                                  result['terminated']),
                                 (wanted.values, wanted.steps, wanted.first_zero, wanted.terminated))
            self.assertTrue(native.request(f'save {path}')['saved'])
            with closing(sqlite3.connect(path)) as connection:
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM d0_objects WHERE kind=13').fetchone(), (0,))
            reopened = Pool(path)
            restored = reopened.analyze(self.slow, self.limits)
            self.assertFalse(restored.complete)
            self.assertEqual(restored.apply(values, steps), equivalent)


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
        first = plan._route(masks[0])
        self.assertEqual(len(first[0]), 0)
        self.assertEqual(len(first[1]), len(positions))
        self.assertEqual(len(plan._routes), len(positions))
        self.assertEqual(len({id(node.cycle.states) for node in plan._routes.values()}), 1)
        common = None
        for mask in masks:
            prefix, cycle, terminal = plan._route(mask)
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
                current = plan.edges[current].next
            for _ in positions:
                expected.append(current)
                current = plan.edges[current].next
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
        prefix, cycle, terminal = plan._route(mask, limit=3)
        self.assertEqual(len(prefix), 3)
        self.assertFalse(cycle)
        self.assertEqual(len(plan.edges), 3)
        self.assertEqual(len(plan._routes), 0)
        self.assertIsNotNone(terminal)
        saved = tuple(prefix)
        full_prefix, full_cycle, terminal = plan._route(mask)
        self.assertFalse(full_prefix)
        self.assertEqual(len(full_cycle), len(positions))
        self.assertIsNone(terminal)
        self.assertEqual(tuple(prefix), saved)
        self.assertEqual(prefix[1:], saved[1:])

    def test_transient_joins_reuse_the_existing_cycle_phase(self):
        source, positions = self.clock()
        plan = source.solver()
        active = 1 << plan.resources[0]
        plan._route(1 | active | (1 << positions[0]))
        shared = next(iter(plan._routes.values())).cycle
        for carrier in (1 << 2, (1 << 0) | (1 << 2)):
            for at in positions:
                mask = carrier | active | (1 << at)
                prefix, cycle, terminal = plan._route(mask)
                self.assertGreaterEqual(len(prefix), 1)
                self.assertLessEqual(len(prefix), len(positions))
                self.assertEqual(prefix[0], mask)
                self.assertIsNone(terminal)
                self.assertIs(plan._routes[mask].cycle, shared)
                current = mask
                for state in prefix:
                    self.assertEqual(state, current)
                    current = plan.edges[current].next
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
            prefix, cycle, terminal = plan._route(mask)
            self.assertFalse(cycle)
            current = mask
            for state in prefix:
                self.assertEqual(state, current)
                self.assertIsNone(plan.edges[state].barrier)
                current = plan.edges[state].next
            self.assertEqual(terminal, current)
            self.assertIsNotNone(plan.edges[current].barrier)
        self.assertEqual(len({id(node.cycle) for node in plan._routes.values()}), 1)


class ResourceIntegrity(unittest.TestCase):
    def test_closed_repeated_block_is_not_a_minimal_cycle_on_native_load(self):
        from pid import Limits, encode
        from test_d0_sqlite import Native
        raw = (((0,), (), (1,)), ((1, 2), (), (0,)))
        limits = Limits(max_depth=0)
        number = encode(raw, limits=limits)[0]
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'double_cycle.sqlite3'
            pool = Pool()
            analysis = pool.analyze(number, limits)
            plan = analysis.parts[0].solver()
            active = 1 << plan.resources[0]
            mask = 1 | active
            plan._edge(mask)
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
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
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
            plan._edge(mask)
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
