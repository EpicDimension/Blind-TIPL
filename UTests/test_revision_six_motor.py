"""Regression checks for exact bounded D0 arithmetic and additive caching."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from d0 import Pool
from d0_journal import Journal
from d0_small_power import NumericLimitExceeded, numeric_budget
from native_test_paths import BUILD
from pid import encode
from test_d0_sqlite import Native
from test_hierarchy import literal_hierarchy_queries, native_query
from test_l0_additive import FLAT, native_analyze, uniform_rings
from test_small_power import binary_power


class LegacyPowerBudget(unittest.TestCase):
    def test_cubic_power_cold_warm_and_reopened(self):
        cases = (
            (((2, 1, 0), (0, 2, 0), (0, 0, 3)), 10, 16),
            (((3, 1, 0), (0, 3, 0), (0, 0, 3)), 65, 108),
        )
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD) as folder:
            for matrix, steps, limit in cases:
                with self.subTest(matrix=matrix, steps=steps):
                    expected = [list(row) for row in binary_power(matrix, steps)]
                    pool = Pool()
                    plan = pool.from_matrix(matrix)
                    with numeric_budget(limit):
                        self.assertEqual(plan.power(steps).tolist(), expected)
                        self.assertEqual(plan.power(steps).tolist(), expected)
                    path = Path(folder) / f'cubic-{steps}.sqlite'
                    pool.save(path)
                    restored = Pool().load(path).from_matrix(matrix)
                    with numeric_budget(limit):
                        self.assertEqual(restored.power(steps).tolist(), expected)
                    with numeric_budget(limit-1), self.assertRaises(NumericLimitExceeded):
                        restored.power(steps)
                    with Native('--in-process', '--max-bits', str(limit)) as native:
                        native.request(f'load {json.dumps(path.as_posix())}')
                        identifier = native.matrix(matrix)
                        self.assertEqual(native.request(f'power {identifier} {steps}')['matrix'], expected)

    def test_application_charges_the_state_without_charging_the_power(self):
        matrix = ((2, 1), (0, 2))
        steps, values = 100, (1, 1)
        expected = (51 << 100, 1 << 100)
        pool = Pool()
        plan = pool.from_matrix(matrix)
        with numeric_budget(106, aggregate_bits=207):
            self.assertEqual(plan.apply(values, steps), expected)
            self.assertEqual(plan.apply(values, steps), expected)
        with numeric_budget(106, aggregate_bits=206), self.assertRaises(NumericLimitExceeded):
            plan.apply(values, steps)
        with numeric_budget(105), self.assertRaises(NumericLimitExceeded):
            plan.apply(values, steps)
        # The unrestricted path can learn signed coefficients wider than the answer.
        self.assertEqual(plan.apply(values, steps), expected)
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder) / 'pair.sqlite'
            pool.save(path)
            restored = Pool().load(path).from_matrix(matrix)
            with numeric_budget(106, aggregate_bits=207):
                self.assertEqual(restored.apply(values, steps), expected)
        with Native('--in-process', '--max-bits', '106') as native:
            identifier = native.matrix(matrix)
            self.assertEqual(tuple(native.request(f'apply {identifier} {steps} 2 1 1')['values']), expected)

    def test_oversized_transient_action_can_vanish(self):
        matrix = ((0, 512, 0), (0, 0, 512), (0, 0, 0))
        plan = Pool().from_matrix(matrix)
        with numeric_budget(10):
            self.assertEqual(plan.apply((1, 1, 512), 3), (0, 0, 0))
            with self.assertRaises(NumericLimitExceeded):
                plan.apply((1, 1, 512), 2)


class ReducedZeroBudget(unittest.TestCase):
    def test_date_agrees_with_python_before_and_after_learning(self):
        pid, _ = encode((((0, 1), (), (2,)), ((2,), (), (0, 1))))
        values = (600, 600, 500)
        entry = '3 600 600 500'
        expected = {}
        with numeric_budget(10):
            for variable in (2, 0):
                result = Pool().analyze(pid).first_zero_global(values, variable)
                self.assertIn(result.status, ('FOUND', 'NEVER'))
                expected[variable] = result.steps if result.status == 'FOUND' else None
        self.assertEqual(expected, {2: 1, 0: None})
        for variable, date in expected.items():
            with Native('--in-process', '--max-bits', '10') as native:
                identifier = native.request(f'analyze {pid}')['id']
                self.assertEqual(native.request(f'firstzeroknown {identifier} {variable} {entry}')['step'],
                                 date)
                self.assertEqual(native.request(f'firstzeroknown {identifier} 0 3 1 1 1')['step'], None)
                self.assertEqual(native.request(f'firstzeroknown {identifier} {variable} {entry}')['step'],
                                 date)
                oversized = native.request(f'firstzeroknown {identifier} {variable} 3 1024 1 1', allow_error=True)
                self.assertEqual(oversized['error'], 'input integer bit limit exceeded')

        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD) as folder:
            path = json.dumps((Path(folder) / 'quotient.sqlite').as_posix())
            with Native('--in-process', '--max-bits', '10') as native:
                identifier = native.request(f'analyze {pid}')['id']
                self.assertEqual(native.request(f'firstzeroknown {identifier} 0 3 1 1 1')['step'], None)
                native.request(f'save {path}')
            with Native('--in-process', '--max-bits', '10') as native:
                native.request(f'load {path}')
                identifier = native.request(f'analyze {pid}')['id']
                for variable, date in expected.items():
                    self.assertEqual(native.request(f'firstzeroknown {identifier} {variable} {entry}')['step'], date)


class AdditiveFusionCache(unittest.TestCase):
    def test_alternating_active_masks_and_horizons_keep_both_fused_operators(self):
        pid, program, entry, names = uniform_rings()
        changed = list(entry)
        changed[names.index(2)] = 1
        cases = ((entry, 9), (tuple(changed), 10))
        expected = tuple(literal_hierarchy_queries(program, values, (steps,))(steps)[0]
                         for values, steps in cases)
        plan = Pool().analyze(pid, FLAT)
        for _ in range(8):
            for (values, steps), state in zip(cases, expected):
                self.assertEqual(plan.apply(values, steps), state)

        recipe = plan.recipe._runtime()
        both = {id(recipe._fused_d0), id(recipe._fused_d0_previous)}
        self.assertIsInstance(recipe._fused_d0[2], tuple)
        self.assertIsInstance(recipe._fused_d0_previous[2], tuple)
        self.assertIsNone(recipe._fused_d0_extra)
        self.assertLessEqual(recipe._fused_d0[3]+recipe._fused_d0_previous[3], 65536)
        for (values, steps), state in zip(cases, expected):
            self.assertEqual(plan.apply(values, steps), state)
            self.assertEqual({id(recipe._fused_d0), id(recipe._fused_d0_previous)}, both)

    def test_sink_balance_changes_reuse_fused_operator_before_and_after_load(self):
        pid, program, values, names = uniform_rings()
        sink = names.index(0)
        inputs = (values[:sink] + (0,) + values[sink+1:], values)
        horizon = 9
        expected = [literal_hierarchy_queries(program, entry, (horizon,))(horizon)[0]
                    for entry in inputs]

        def check(pool):
            plan = pool.analyze(pid, FLAT)
            for _ in range(8):
                for entry, state in zip(inputs, expected):
                    self.assertEqual(plan.apply(entry, horizon), state)
            recipe = plan.recipe._runtime()
            memo = recipe._fused_d0
            self.assertIsInstance(memo[2], tuple)
            for entry, state in zip(inputs, expected):
                self.assertEqual(plan.apply(entry, horizon), state)
                self.assertIs(recipe._fused_d0, memo)

        pool = Pool()
        check(pool)
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder) / 'additive.sqlite'
            pool.save(path)
            check(Pool().load(path))

    def test_eight_exact_keys_and_bounded_eviction(self):
        pid, program, entry, names = uniform_rings()
        changed = list(entry)
        changed[names.index(2)] = 1
        cases = [(values, steps, literal_hierarchy_queries(program, values, (steps,))(steps)[0])
                 for steps in range(8, 12) for values in (entry, tuple(changed))]
        pool = Pool()
        journal = pool._journal = Journal(False)
        plan = pool.analyze(pid, FLAT)
        for _ in range(6):
            for values, steps, state in cases:
                self.assertEqual(plan.apply_d0(values, steps).values, state)
        recipe = plan.recipe._runtime()

        def entries():
            return (recipe._fused_d0, recipe._fused_d0_previous, *recipe._fused_d0_extra)

        operators = {id(slot) for slot in entries()}
        self.assertEqual(len(operators), 8)
        self.assertTrue(all(type(slot[2]) is tuple for slot in entries()))
        self.assertLessEqual(recipe._fused_bytes(), 65536)
        retained = journal.retained
        for values, steps, state in cases:
            self.assertEqual(plan.apply(values, steps), state)
        self.assertEqual({id(slot) for slot in entries()}, operators)
        self.assertEqual(journal.retained, retained)

        evicted = entries()[-1][:2]
        plan.apply(entry, 12)
        self.assertEqual(len(entries()), 8)
        self.assertNotIn(evicted, (slot[:2] for slot in entries()))
        self.assertLessEqual(recipe._fused_bytes(), 65536)

        before, retained = recipe._fused_bytes(), journal.retained
        with patch('components._FUSED_CACHE_BYTES', 2000):
            recipe._remember_fused(13, 1, 1, insert=True)
        self.assertLessEqual(recipe._fused_bytes(), 2000)
        self.assertEqual(journal.retained - retained, recipe._fused_bytes() - before)

    def test_native_projection_learns_rotating_horizons_and_reopens_in_python(self):
        pid, program, entry, names = uniform_rings()
        horizons = tuple(range(8, 16))
        stop = names.index(1)
        oracle = literal_hierarchy_queries(program, entry, horizons)
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder) / 'additive-horizons.sqlite'
            arg = json.dumps(path.as_posix())
            pool = Pool()
            pool.analyze(pid, FLAT).apply(entry, horizons[0])
            pool.save(path)
            with Native('--in-process') as native:
                native.request('load ' + arg)
                identifier = native_analyze(native, pid, FLAT)['id']

                def check(operation):
                    for steps in horizons:
                        result = native_query(native, operation, identifier, entry, steps)
                        self.assertEqual(tuple(result['values']), oracle(steps)[0])

                check('applyd0')
                before = native.request('memoryprofile')['retained']
                for _ in range(6):
                    check('applyd0')
                warm = native.request('memoryprofile')['retained']
                self.assertGreater(warm, before)
                for _ in range(2):
                    check('applyl0')
                self.assertEqual(native.request('memoryprofile')['retained'], warm)
                for steps in horizons:
                    result = native_query(native, 'evaluatel0', identifier, entry, steps, stop)
                    state, elapsed, date, found = oracle(steps, stop)
                    self.assertEqual((tuple(result['values']), result['steps'], result['first_zero'],
                                      result['terminated']), (state, elapsed, date, found))
                native.request('save ' + arg)
            reopened = Pool().load(path, programs=[(pid, FLAT)]).analyze(pid, FLAT)
            for steps in horizons:
                self.assertEqual(reopened.apply(entry, steps), oracle(steps)[0])
                result = reopened.evaluate(entry, steps, stop_variable=stop)
                self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                                 oracle(steps, stop))
