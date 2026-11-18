"""Independent L0 components may add to the same write-only coordinate."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from d0 import Pool
from pid import Limits, decode, encode
from test_d0_sqlite import Native
from test_hierarchy import literal_hierarchy_queries, native_query
from test_l0_global import RATE


FLAT = Limits(max_depth=0)
MIXED = (*RATE[:-1], ((4,), (), (1, 6)), ((5,), (7,), (6,)))
SINKS = (
    ((0,), (8,), (1, 5)), ((1,), (), (0, 6)),
    ((2,), (), (3, 5)), ((3,), (), (4, 6)), ((4,), (), (2,)),
)
GUARD_READER = (*SINKS, ((9,), (5,), (10,)))
SOURCE_READER = (*SINKS, ((5,), (), (10,)))


def prepare(rows, values, limits):
    pid, names = encode(rows, limits=limits, index_to_name=True)
    return pid, decode(pid, limits=limits), tuple(values[v] for v in names), names


def native_analyze(native, pid, limits):
    return native.request(f'analyze {pid}' + (' 0 - - -' if limits == FLAT else ''))


def mask_of(values):
    return sum(1 << i for i, value in enumerate(values) if value)


def uniform_rings():
    rows, values = [], [91]
    for size in (3, 5, 7, 11, 13):
        first = len(values)
        scratch = first + size
        rows.append(((first,), (), (scratch, 0)))
        rows.extend(((i+1,), (), (i,)) for i in range(first, scratch-1))
        rows.append(((scratch,), (), (scratch-1,)))
        values.extend((4,) + (0,)*size)
    return prepare(rows, values, FLAT)


def guarded_rings(periodic=False):
    rows, values, starts, flags = [], [91], [], []
    for size in (3, 5, 7):
        first = len(values)
        scratch, flag = first + size, first + size + 1
        if periodic:
            tap, other, flag_scratch = flag + 1, flag + 2, flag + 3
            rows.extend((((first,), (), (scratch, tap)),
                         ((tap,), (flag,), (0,)), ((tap,), (), ())))
        else:
            rows.append(((first,), (flag,), (scratch, 0)))
        rows.extend(((i+1,), (), (i,)) for i in range(first, scratch-1))
        rows.append(((scratch,), (), (scratch-1,)))
        values.extend((4,) + (0,)*size + (1,))
        if periodic:
            rows.extend((((flag,), (), (flag_scratch,)), ((other,), (), (flag,)),
                         ((flag_scratch,), (), (other,))))
            values.extend((0, 0, 0))
        starts.append(first)
        flags.append(flag)
    return (*prepare(rows, values, FLAT), tuple(starts), tuple(flags))


class AdditiveOutputs(unittest.TestCase):
    def check_queries(self, rows, inputs, limits, native):
        horizons = (0, 1, 2, 9, 81)
        pool = Pool()
        for values in inputs:
            pid, program, entry, names = prepare(rows, values, limits)
            plan = pool.analyze(pid, limits)
            if rows == SINKS:
                self.assertEqual(len(plan.recipe._runtime().parts), 2)
            elif rows in (GUARD_READER, SOURCE_READER):
                self.assertIs(plan.recipe._runtime(), plan.recipe)
            oracle = literal_hierarchy_queries(program, entry, horizons)
            identifier = native_analyze(native, pid, limits)['id']
            for horizon in horizons:
                expected = oracle(horizon)[0]
                self.assertEqual(plan.apply(entry, horizon), expected)
                actual = native_query(native, 'applyl0', identifier, entry, horizon)
                self.assertEqual(tuple(actual['values']), expected)
                if rows != MIXED:
                    mask = mask_of(entry)
                    self.assertEqual(plan.mask_after(mask, horizon), mask_of(expected))
                    actual = native.request(f'maskl0 {identifier} {mask} {horizon}')
                    self.assertEqual(actual['mask'], mask_of(expected))
                for stop in range(len(names)):
                    state, elapsed, date, found = oracle(horizon, stop)
                    result = plan.evaluate(entry, horizon, stop_variable=stop)
                    self.assertEqual((result.values, result.steps, result.terminated), (state, elapsed, found))
                    answer = native_query(native, 'evaluatel0', identifier, entry, horizon, stop)
                    self.assertEqual((tuple(answer['values']), answer['steps'], answer['terminated']),
                                     (state, elapsed, found))
                    proof = plan.first_zero_until(entry, horizon, stop)
                    native_proof = native_query(native, 'firstzerountil', identifier, entry, horizon, stop)
                    self.assertEqual(proof.steps if proof.status == 'FOUND' else None, date)
                    self.assertEqual(native_proof['steps'] if native_proof['status'] == 'FOUND' else None, date)
                    if found:
                        self.assertEqual((result.first_zero, answer['first_zero']), (date, date))

    def test_states_masks_and_stop_in_both_l0_namespaces(self):
        values = [3, 0, 7, 2, 0, 11, (1 << 90)+7, 0, 1, 9, 0]
        alternate = values.copy()
        alternate[5] = alternate[6] = alternate[8] = 0
        with Native() as native:
            for limits in (None, FLAT):
                for rows in (SINKS, GUARD_READER, SOURCE_READER, MIXED):
                    with self.subTest(limits=limits, rows=rows):
                        self.check_queries(rows, (values, alternate), limits, native)

    def test_partial_projection_does_not_publish_partial_accumulator(self):
        values = (1, 3, 0, 0, 0, 22, 91, 1)
        pid, program, entry, names = prepare(MIXED, values, FLAT)
        plan = Pool().analyze(pid, FLAT)
        oracle = literal_hierarchy_queries(program, entry, (3,))
        sink, source, guard = map(names.index, (6, 5, 7))
        self.assertFalse(plan.complete)
        expected = {v: oracle(3)[0][v] for v in (source, guard)}
        with Native() as native:
            analysis = native_analyze(native, pid, FLAT)
            identifier = analysis['id']
            self.assertNotIn(sink, analysis['readonly'])
            for mode, query in (('applyd0', plan.apply_d0), ('applyknown', plan.evaluate_known)):
                native_result = native_query(native, mode, identifier, entry, 3)
                projection = query(entry, 3)
                self.assertEqual(dict(zip(projection.indices, projection.values)), expected)
                self.assertEqual(dict(zip(native_result['indices'], native_result['values'])), expected)
                self.assertFalse(native_result['complete'])
            projection = plan.evaluate_known(entry, 3, stop_variable=source)
            native_result = native_query(native, 'evaluateknown', identifier, entry, 3, source)
            self.assertEqual((projection.steps, projection.first_zero, projection.terminated), (1, 1, True))
            self.assertEqual((native_result['steps'], native_result['first_zero'], native_result['terminated']),
                             (1, 1, True))
            status = native.request('firstzeroglobal ' + ' '.join(map(str, (identifier, sink, len(entry), *entry))))
            self.assertEqual(status['status'], 'NEVER')
            self.assertEqual(plan.first_zero_global(entry, sink).status, 'NEVER')
            self.assertNotIn(sink, plan.parameters)

    def test_complete_shared_sink_keeps_all_known_contributions(self):
        rows = (((0, 1), (), (3,)), ((2,), (), (3,)))
        pid, program, entry, names = prepare(rows, (7, 2, 17, 90), FLAT)
        plan = Pool().analyze(pid, FLAT)
        expected = literal_hierarchy_queries(program, entry, (0, 3))
        sink = names.index(3)
        with Native() as native:
            identifier = native_analyze(native, pid, FLAT)['id']
            for horizon in (0, 3):
                projected = plan.evaluate_known(entry, horizon)
                actual = native_query(native, 'applyknown', identifier, entry, horizon)
                self.assertEqual(projected.values, expected(horizon)[0])
                self.assertEqual(tuple(actual['values']), expected(horizon)[0])
                self.assertTrue(actual['complete'])
                d0 = plan.apply_d0(entry, horizon)
                self.assertEqual(sink in d0.indices, horizon == 0)
                d0 = native_query(native, 'applyd0', identifier, entry, horizon)
                self.assertEqual(sink in d0['indices'], horizon == 0)

    def test_write_only_sink_can_have_infinite_supply(self):
        pid, _, entry, names = prepare(SINKS, (3, 0, 7, 2, 0, 11, 17, 0, 1), FLAT)
        plan = Pool().analyze(pid, FLAT)
        sink = names.index(5)
        self.assertFalse(plan.supply_finite(sink))
        self.assertEqual(plan.first_zero_global(entry, sink).status, 'NEVER')

    def test_single_step_keeps_known_d0_stop_proof(self):
        pid, _, entry, names = prepare(SINKS, (3, 0, 7, 0, 0, 11, 16, 0, 1), FLAT)
        plan = Pool().analyze(pid, FLAT)
        stop = names.index(0)
        plan.apply(entry, 1)
        self.assertEqual(plan.first_zero_until(entry, 1, stop).status, 'NEVER')
        with Native('--in-process') as native:
            identifier = native_analyze(native, pid, FLAT)['id']
            native_query(native, 'applyl0', identifier, entry, 1)
            self.assertEqual(native_query(native, 'firstzerountil', identifier, entry, 1, stop)['status'], 'NEVER')

    def test_hot_support_shape_accepts_different_amounts_and_sink_balances(self):
        values = (3, 0, 7, 2, 0, 11, 17, 0, 1)
        pid, program, original, names = prepare(SINKS, values, FLAT)
        plan = Pool().analyze(pid, FLAT)
        with Native() as native:
            identifier = native_analyze(native, pid, FLAT)['id']
            for trial in range(15):
                entry = [v * (1 + trial * (i + 1)) for i, v in enumerate(original)]
                if trial == 10:
                    entry[names.index(8)] = 0
                if trial == 12:
                    entry[names.index(5)] = 0
                horizon = 129
                expected = literal_hierarchy_queries(program, entry, (horizon,))(horizon)[0]
                self.assertEqual(plan.apply(entry, horizon), expected)
                actual = native_query(native, 'applyl0', identifier, entry, horizon)
                self.assertEqual(tuple(actual['values']), expected)

    def test_uniform_hot_state_keeps_learning_new_supports(self):
        pid, program, entry, names = uniform_rings()
        horizon, stop = 129, names.index(1)
        oracle = literal_hierarchy_queries(program, entry, (0, 1, horizon, horizon+1))
        with Native('--in-process') as native:
            identifier = native_analyze(native, pid, FLAT)['id']
            for _ in range(8):
                result = native_query(native, 'applyl0', identifier, entry, horizon)
                self.assertEqual(tuple(result['values']), oracle(horizon)[0])

            learned = native.request('stats')['successor_computations']
            wide = tuple(value << (150+i) for i, value in enumerate(entry))
            expected = literal_hierarchy_queries(program, wide, (horizon,))(horizon)[0]
            result = native_query(native, 'applyl0', identifier, wide, horizon)
            self.assertEqual(tuple(result['values']), expected)
            self.assertEqual(native.request('stats')['successor_computations'], learned)

            changed = list(entry)
            changed[names.index(2)] = 1
            expected = literal_hierarchy_queries(program, changed, (horizon,))(horizon)[0]
            result = native_query(native, 'applyl0', identifier, changed, horizon)
            self.assertEqual(tuple(result['values']), expected)
            expanded = native.request('stats')['successor_computations']
            self.assertGreater(expanded, learned)
            for values, state in ((entry, oracle(horizon)[0]), (changed, expected)):
                result = native_query(native, 'applyl0', identifier, values, horizon)
                self.assertEqual(tuple(result['values']), state)
            self.assertEqual(native.request('stats')['successor_computations'], expanded)

            for t in (0, 1, horizon+1, horizon):
                result = native_query(native, 'applyl0', identifier, entry, t)
                self.assertEqual(tuple(result['values']), oracle(t)[0])
                state, steps, date, found = oracle(t, stop)
                result = native_query(native, 'evaluatel0', identifier, entry, t, stop)
                self.assertEqual((tuple(result['values']), result['steps'], result['terminated']),
                                 (state, steps, found))
                proof = native_query(native, 'firstzerountil', identifier, entry, t, stop)
                self.assertEqual(proof['steps'] if proof['status'] == 'FOUND' else None, date)
                if found:
                    self.assertEqual(result['first_zero'], date)

    def test_uniform_hot_state_respects_numeric_budget(self):
        pid, program, entry, _ = uniform_rings()
        horizon = 129
        expected = literal_hierarchy_queries(program, entry, (horizon,))(horizon)[0]
        with Native('--in-process', '--max-bits', '16') as native:
            identifier = native_analyze(native, pid, FLAT)['id']
            for _ in range(8):
                result = native_query(native, 'applyl0', identifier, entry, horizon)
                self.assertEqual(tuple(result['values']), expected)
            larger = tuple(value << 8 for value in entry)
            request = ' '.join(map(str, ('applyl0', identifier, horizon, len(larger), *larger)))
            self.assertIn('limite numerico', native.request(request, allow_error=True)['error'])
            result = native_query(native, 'applyl0', identifier, entry, horizon)
            self.assertEqual(tuple(result['values']), expected)

    def test_uniform_hot_state_reuses_cross_engine_supports(self):
        pid, program, entry, names = uniform_rings()
        horizon, stop = 129, names.index(1)
        changed = list(entry)
        changed[names.index(2)] = 1
        expected = literal_hierarchy_queries(program, entry, (horizon,))
        new = literal_hierarchy_queries(program, changed, (horizon,))
        pool = Pool()
        plan = pool.analyze(pid, FLAT)
        self.assertEqual(plan.apply(entry, horizon), expected(horizon)[0])
        folder = Path(__file__).resolve().parents[1]/'build'
        folder.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=folder) as tmp:
            path = Path(tmp) / 'uniform.sqlite'
            arg = json.dumps(path.as_posix())
            pool.save(path)
            for selected in (False, True):
                load = f'loadselectedlearned 1 {pid} 0 - - - ' if selected else 'load '
                with Native('--in-process') as native:
                    native.request(load + arg)
                    identifier = native_analyze(native, pid, FLAT)['id']
                    learned = native.request('stats')['successor_computations']
                    for _ in range(8):
                        result = native_query(native, 'applyl0', identifier, entry, horizon)
                        self.assertEqual(tuple(result['values']), expected(horizon)[0])
                    self.assertEqual(native.request('stats')['successor_computations'], learned)
                    if selected:
                        result = native_query(native, 'applyl0', identifier, changed, horizon)
                        self.assertEqual(tuple(result['values']), new(horizon)[0])
                        self.assertGreater(native.request('stats')['successor_computations'], learned)
                        native.request('save ' + arg)
            for programs in (None, [(pid, FLAT)]):
                recovered = Pool().load(path, programs=programs)
                plan = recovered.analyze(pid, FLAT)
                learned = recovered.stats()['successor_computations']
                self.assertEqual(plan.apply(entry, horizon), expected(horizon)[0])
                self.assertEqual(plan.apply(changed, horizon), new(horizon)[0])
                self.assertEqual(recovered.stats()['successor_computations'], learned)
                result = plan.evaluate(changed, horizon, stop_variable=stop)
                self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                                 new(horizon, stop))

    def test_permutation_accumulators_keep_exact_small_and_large_powers(self):
        from d0_small_power import numeric_budget

        columns = ((1,), (0,), (3,), (4,), (2,), (0, 3, 5), (0, 1, 4, 6))
        rows = tuple(tuple(int(i in sources) for i in range(len(columns))) for sources in columns)
        simple = tuple(tuple(int(i in sources) for i in range(len(columns)))
                       for sources in (*columns[:5], (0, 5), (4, 6)))
        matrix = Pool().from_matrix(rows).kernel
        fast_pool = Pool()
        fast = fast_pool.from_matrix(simple).kernel
        large = (1 << 96) + 5
        with Native('--in-process') as native:
            identifier = native.matrix(rows)
            for t in (0, 1, 63, 64, 129, large):
                expected = native.request(f'power {identifier} {t}')['matrix']
                self.assertEqual(matrix.power(t).array.tolist(), expected)
            self.assertEqual(matrix.power(large).array.tolist()[6][:2], [large, large])
            identifier = native.matrix(simple)
            for t in (64, 129, large):
                expected = native.request(f'power {identifier} {t}')['matrix']
                self.assertEqual(fast.power(t).array.tolist(), expected)
            self.assertEqual(fast.power(large).array.tolist()[5][:2], [(large+1)//2, large//2])
        self.assertEqual(fast_pool.stats()['matrix_products'], 0)

        with numeric_budget(6), self.assertRaisesRegex(RuntimeError, 'limite numerico'):
            Pool().from_matrix(simple).kernel.power(129)
        with numeric_budget(128):
            exact = Pool().from_matrix(simple).kernel.power(129).array.tolist()
            self.assertEqual(exact, fast.power(129).array.tolist())
        with numeric_budget(95), self.assertRaisesRegex(RuntimeError, 'limite numerico'):
            fast.power(large)
        with numeric_budget(104, aggregate_bits=64), self.assertRaisesRegex(RuntimeError, 'limite numerico'):
            fast.power(large)

    def test_guarded_mixed_power_checkpoint_reopens_in_gmp(self):
        rows = list(MIXED)
        values = [1, 3, 0, 0, 0, 2, 91, 1]
        for size in (3, 5, 7, 11, 3, 5, 7, 11):
            first = len(values)
            scratch = first + size
            rows.append(((first,), (scratch+1,), (scratch, 6)))
            rows.extend(((i+1,), (), (i,)) for i in range(first, scratch-1))
            rows.append(((scratch,), (), (scratch-1,)))
            values.extend((4,) + (0,)*size + (1,))
        pid, program, entry, names = prepare(rows, values, FLAT)
        horizon, stop = 129, names.index(5)
        oracle = literal_hierarchy_queries(program, entry, (horizon,))
        expected = oracle(horizon)[0]
        stopped, elapsed, date, found = oracle(horizon, stop)
        pool = Pool()
        self.assertEqual(pool.analyze(pid, FLAT).apply(entry, horizon), expected)
        powers = [(matrix.array.tolist(), matrix.powers[128].array.tolist())
                  for matrix in pool._matrices.values() if matrix.powers and 128 in matrix.powers]
        self.assertTrue(powers)

        folder = Path(__file__).resolve().parents[1]/'build'
        folder.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=folder) as tmp:
            path = Path(tmp) / 'guarded-power.sqlite'
            arg = json.dumps(path.as_posix())
            pool.save(path)
            for command in ('load ', f'loadselectedlearned 1 {pid} 0 - - - '):
                with Native('--in-process') as native:
                    native.request(command + arg)
                    before = native.request('stats')['matrix_products']
                    for matrix, powered in powers:
                        identifier = native.matrix(matrix)
                        self.assertEqual(native.request(f'power {identifier} 128')['matrix'], powered)
                    self.assertEqual(native.request('stats')['matrix_products'], before)
                    identifier = native_analyze(native, pid, FLAT)['id']
                    result = native_query(native, 'applyl0', identifier, entry, horizon)
                    self.assertEqual(tuple(result['values']), expected)
                    result = native_query(native, 'evaluatel0', identifier, entry, horizon, stop)
                    self.assertEqual((tuple(result['values']), result['steps'], result['first_zero'],
                                      result['terminated']), (stopped, elapsed, date, found))

    def test_cross_sqlite_reopen_including_selected_root(self):
        pid, program, entry, names = prepare(MIXED, (1, 3, 0, 0, 0, 22, 91, 1), FLAT)
        pool = Pool()
        stop = names.index(5)
        oracle = literal_hierarchy_queries(program, entry, (37,))
        expected, steps, date, found = oracle(37, stop)
        plan = pool.analyze(pid, FLAT)
        plan.apply(entry, 37)
        lanes = [part.word.program for part in plan.recipe._runtime().parts
                 if part.family == 'D0' and part.word.prepared is not None]
        self.assertTrue(lanes)
        folder = Path(__file__).resolve().parents[1]/'build'
        folder.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=folder) as tmp, Native('--in-process') as native:
            path = Path(tmp) / 'additive.sqlite'
            arg = json.dumps(path.as_posix())
            pool.save(path)
            native.request(f'loadselectedlearned 1 {pid} 0 - - - {arg}')
            info = native_analyze(native, pid, FLAT)
            identifier = info['id']
            result = native_query(native, 'evaluatel0', identifier, entry, 37, stop)
            self.assertEqual((tuple(result['values']), result['steps'], result['first_zero'],
                              result['terminated']), (expected, steps, date, found))
            native_query(native, 'applyl0', identifier, entry, 37)
            native.request('save ' + arg)
            for programs in (None, [(pid, FLAT)]):
                analysis = Pool().load(path, programs=programs).analyze(pid, FLAT)
                restored = [part.word.program for part in analysis.recipe._runtime().parts
                            if part.family == 'D0' and part.word.prepared is not None]
                self.assertEqual(restored, lanes)
                result = analysis.evaluate(entry, 37, stop_variable=stop)
                self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                                 (expected, steps, date, found))
                self.assertEqual(analysis.apply(entry, 37), oracle(37)[0])

    def test_guarded_rings_alternate_support_horizon_and_phase(self):
        horizons = (0, 1, 2, 5, 9, 64, 65, 129, 131)
        distant = ((1 << 96) + 4, (1 << 96) + 5)
        for periodic in (False, True):
            pid, program, entry, names, starts, flags = guarded_rings(periodic)
            sink, first = names.index(0), names.index(starts[0])
            # Change the first lane's data support while preserving its guard.
            shifted = list(entry)
            shifted[first] = 0
            shifted[names.index(starts[0]+1)] = (1 << 150)+7
            changed = list(entry)
            changed[names.index(flags[0])] = 0
            if periodic:
                changed[names.index(flags[0]+2)] = 1
                changed[names.index(starts[0]+3)] = 3  # Seed the data scratch before the first pass.
            entries = (entry, tuple(shifted), tuple(changed))
            small = [literal_hierarchy_queries(program, values, horizons) for values in entries]

            # Once the short transients end, these fixtures have a common private-state period.
            # Its numeric effect on the shared sink is a constant addition.
            period = 210 if periodic else 105
            def distant_state(values, t):
                prefix = 7
                copies, phase = divmod(t-prefix, period)
                literal = literal_hierarchy_queries(program, values, (prefix, period+prefix, phase+prefix))
                initial, repeated = literal(prefix)[0], literal(period+prefix)[0]
                self.assertEqual(initial[:sink]+initial[sink+1:], repeated[:sink]+repeated[sink+1:])
                tail = list(literal(phase+prefix)[0])
                tail[sink] += copies * (repeated[sink]-initial[sink])
                return tuple(tail)

            with Native('--in-process') as native:
                identifier = native_analyze(native, pid, FLAT)['id']
                for _ in range(2):
                    for t in (*horizons, *distant):
                        for i, values in enumerate(entries):
                            expected = distant_state(values, t) if t in distant else small[i](t)[0]
                            actual = native_query(native, 'applyl0', identifier, values, t)
                            self.assertEqual(tuple(actual['values']), expected)
                            for stop in (first, names.index(flags[0]), sink):
                                if t in distant:
                                    state, elapsed, date, found = small[i](horizons[-1], stop)
                                    if not found:
                                        state, elapsed = expected, t
                                else:
                                    state, elapsed, date, found = small[i](t, stop)
                                out = native_query(native, 'evaluatel0', identifier, values, t, stop)
                                self.assertEqual((tuple(out['values']), out['steps'], out['terminated']),
                                                 (state, elapsed, found))
                                proof = native_query(native, 'firstzerountil', identifier, values, t, stop)
                                self.assertEqual(proof['steps'] if proof['status'] == 'FOUND' else None, date)
                                if found:
                                    self.assertEqual(out['first_zero'], date)
                                elif out['first_zero'] is not None:
                                    self.assertGreater(out['first_zero'], t)

    def test_same_initial_face_can_have_different_successors_and_stop(self):
        rows = (((0,), (1,), (3,)), ((2,), (), (1,)))
        pid, program, no_refill, names = prepare(rows, (7, 0, 0, 0), FLAT)
        refill = list(no_refill)
        refill[names.index(2)] = 1
        stop = names.index(0)
        with Native('--in-process') as native:
            identifier = native_analyze(native, pid, FLAT)['id']
            for values, status, date in ((no_refill, 'NEVER', None), (refill, 'FOUND', 2))*5:
                for t in (129, 65, 13):
                    expected = literal_hierarchy_queries(program, values, (t,))
                    state = native_query(native, 'applyl0', identifier, values, t)
                    self.assertEqual(tuple(state['values']), expected(t)[0])
                    proof = native_query(native, 'firstzerountil', identifier, values, t, stop)
                    self.assertEqual(proof['status'], status)
                    self.assertEqual(proof['steps'] if status == 'FOUND' else None, date)

    def test_invariant_guarded_rings_reuse_cycles_for_distinct_horizons(self):
        pid, program, entry, names, starts, flags = guarded_rings()
        shifted = list(entry)
        shifted[names.index(starts[0])], shifted[names.index(starts[0]+1)] = 0, 7
        disabled = list(entry)
        disabled[names.index(flags[0])] = 0
        entries = (entry, tuple(shifted), tuple(disabled))
        horizons = (512, *range(517, 552, 2))
        expected = [literal_hierarchy_queries(program, values, horizons) for values in entries]
        with Native('--in-process') as native:
            identifier = native_analyze(native, pid, FLAT)['id']
            for values in entries*2:
                native_query(native, 'applyl0', identifier, values, horizons[0])
            before = native.request('stats')
            for j, t in enumerate(horizons[1:]):
                i = j % len(entries)
                out = native_query(native, 'applyl0', identifier, entries[i], t)
                self.assertEqual(tuple(out['values']), expected[i](t)[0])
            after = native.request('stats')
            self.assertLessEqual(after['power_misses'] - before['power_misses'], len(starts))
            self.assertEqual(after['matrix_products'], before['matrix_products'])
            self.assertEqual(after['successor_computations'], before['successor_computations'])

    def test_guarded_rings_keep_the_numeric_quota_when_horizon_changes(self):
        pid, program, entry, names, starts, _ = guarded_rings()
        wide = list(entry)
        wide[names.index(starts[0])] <<= 10
        with Native('--in-process', '--max-bits', '16') as native:
            identifier = native_analyze(native, pid, FLAT)['id']
            for t in (64, 67, 91, 129, 67, 129):
                literal = literal_hierarchy_queries(program, entry, (t,))
                out = native_query(native, 'applyl0', identifier, entry, t)
                self.assertEqual(tuple(out['values']), literal(t)[0])
            t = 131
            request = ' '.join(map(str, ('applyl0', identifier, t, len(wide), *wide)))
            self.assertIn('limite numerico', native.request(request, allow_error=True)['error'])
            literal = literal_hierarchy_queries(program, entry, (t,))
            out = native_query(native, 'applyl0', identifier, entry, t)
            self.assertEqual(tuple(out['values']), literal(t)[0])

    def test_periodic_guarded_rings_reopen_with_phases_and_new_support(self):
        pid, program, entry, names, starts, flags = guarded_rings(periodic=True)
        stop = names.index(flags[0])
        phase = list(entry)
        phase[stop], phase[names.index(flags[0]+2)] = 0, 1
        changed = list(entry)
        changed[names.index(starts[0]+1)] = 11
        inputs = (entry, tuple(phase), tuple(changed))
        horizons = (129, 130, 257)
        expected = [literal_hierarchy_queries(program, values, horizons) for values in inputs]
        pool = Pool()
        plan = pool.analyze(pid, FLAT)
        for i, values in enumerate(inputs[:2]):
            self.assertEqual(plan.apply(values, 129), expected[i](129)[0])
        self.assertGreater(pool.stats()['successor_computations'], 0)

        folder = Path(__file__).resolve().parents[1]/'build'
        folder.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=folder) as tmp:
            path = Path(tmp) / 'periodic-guards.sqlite'
            arg = json.dumps(path.as_posix())
            pool.save(path)
            for selected in (False, True):
                load = f'loadselectedlearned 1 {pid} 0 - - - ' if selected else 'load '
                with Native('--in-process') as native:
                    native.request(load + arg)
                    identifier = native_analyze(native, pid, FLAT)['id']
                    learned = native.request('stats')['successor_computations']
                    for t in horizons:
                        for i, values in enumerate(inputs[:2]):
                            out = native_query(native, 'applyl0', identifier, values, t)
                            self.assertEqual(tuple(out['values']), expected[i](t)[0])
                    self.assertEqual(native.request('stats')['successor_computations'], learned)
                    if selected:
                        out = native_query(native, 'applyl0', identifier, changed, 257)
                        self.assertEqual(tuple(out['values']), expected[2](257)[0])
                        self.assertGreater(native.request('stats')['successor_computations'], learned)
                    native.request('save ' + arg)
            for programs in (None, [(pid, FLAT)]):
                recovered = Pool().load(path, programs=programs)
                plan = recovered.analyze(pid, FLAT)
                learned = recovered.stats()['successor_computations']
                for i, values in enumerate(inputs):
                    for t in horizons:
                        self.assertEqual(plan.apply(values, t), expected[i](t)[0])
                        result = plan.evaluate(values, t, stop_variable=stop)
                        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                                         expected[i](t, stop))
                self.assertEqual(recovered.stats()['successor_computations'], learned)
