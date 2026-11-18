"""Boundaries for materialized states and resident matrices."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from concurrent.futures import ThreadPoolExecutor
from math import comb
import unittest
from unittest.mock import patch

from d0 import Pool
from d0_hot import _Scatter
from d0_small_power import LIMIT_ERROR, binomial_exceeds_bits, numeric_budget
from l0_generic import GenericPlan, _replay_live
from pid import Call, encode
from resources import _consumption, _series


class MaterializationTests(unittest.TestCase):
    def test_aggregate_and_coordinate_limits_revalidate_a_hot_matrix(self):
        program = Pool().from_matrix(((3, 0), (0, 0)))
        self.assertEqual(program.power(2).tolist(), [[9, 0], [0, 0]])
        with numeric_budget(4, aggregate_bits=7):
            self.assertEqual(program.power(2).tolist(), [[9, 0], [0, 0]])
        with numeric_budget(4, aggregate_bits=6):
            with self.assertRaisesRegex(RuntimeError, LIMIT_ERROR):
                program.power(2)
            self.assertEqual(program.power(1).tolist(), [[3, 0], [0, 0]])
        with numeric_budget(3, aggregate_bits=7):
            with self.assertRaisesRegex(RuntimeError, LIMIT_ERROR):
                program.power(2)
            self.assertEqual(program.power(0).tolist(), [[1, 0], [0, 1]])
        with numeric_budget(0, aggregate_bits=1):
            self.assertEqual(program.power(2).tolist(), [[9, 0], [0, 0]])

    def test_state_aggregate_and_stop_keep_separate_domains(self):
        program = Pool().from_matrix(((0, 0, 0), (1, 0, 0), (1, 0, 0)))
        values = (4, 0, 0)
        with numeric_budget(3, aggregate_bits=7):
            result = program.evaluate(values, 1 << 96, stop_variable=0)
            self.assertEqual((result.values, result.steps, result.first_zero), ((0, 4, 4), 1, 1))
        with numeric_budget(3, aggregate_bits=6):
            for steps in (1, 1):
                with self.assertRaisesRegex(RuntimeError, LIMIT_ERROR):
                    program.apply(values, steps)
        with numeric_budget(3, aggregate_bits=4):
            with self.assertRaisesRegex(RuntimeError, LIMIT_ERROR):
                program.apply(values, 0)

    def test_scatter_and_binomial_materialization(self):
        scatter = _Scatter((0, 0, 2))
        with numeric_budget(8):
            self.assertEqual(scatter.apply((127, 128, 0), 1), (255, 0, 0))
            with self.assertRaisesRegex(RuntimeError, LIMIT_ERROR):
                scatter.apply((128, 128, 0), 1)
            self.assertEqual(_series((1,), 255), 255)
            self.assertEqual(_series((-31, 1), 63), 0)
            self.assertEqual(_series((31, -1), 63, 17), 0)
            self.assertEqual(_consumption(2, ((0, 1),), (1,), 8, None), 255)
            self.assertEqual(_consumption(128, ((0, 1),), (1,), 2, None), 129)
            self.assertEqual(_consumption(256, ((0, 1),), (1,), 1, None), 1)
            with self.assertRaisesRegex(RuntimeError, LIMIT_ERROR):
                _series((1,), 256)
            with patch('resources.comb', side_effect=AssertionError('unbounded combination')):
                with self.assertRaisesRegex(RuntimeError, LIMIT_ERROR):
                    _series((0,)*19+(1,), 1 << 60000)
                self.assertEqual(_series((0,)*19+(1,), 1 << 60000, 17), 17)

    def test_binomial_lower_bound_never_rejects_a_value_that_fits(self):
        for n in range(48):
            for k in range(n+1):
                bits = comb(n, k).bit_length()
                self.assertFalse(binomial_exceeds_bits(n, k, bits), (n, k, bits))

    def test_brent_skip_checks_state_and_can_prove_stop_without_exterior_growth(self):
        plan = GenericPlan((((0,), (), (1, 2)), ((1,), (), (0,))), 3)
        with numeric_budget(8):
            self.assertEqual(plan.run((16, 0, 0), 15).values, (16, 0, 240))
            with self.assertRaisesRegex(RuntimeError, LIMIT_ERROR):
                plan.run((16, 0, 0), 16)
            self.assertEqual(plan.run_bounded((16, 0, 0), 32, 0).status, 'NEVER')
            for horizon in (1, 16, 128):
                self.assertEqual(plan.run_bounded((255, 0, 1), horizon, 0).status, 'NEVER')

    def test_replay_checks_the_surviving_values(self):
        matrix = ((2, 0, 0), (0, 2, 0), (0, 0, 1))
        with numeric_budget(8):
            self.assertEqual(_replay_live((1, 1), (None, 0), ((matrix, 7, ()),), 1), (128, 0))
            with self.assertRaisesRegex(RuntimeError, LIMIT_ERROR):
                _replay_live((1, 1), (None, 0), ((matrix, 8, ()),), 1)
            with patch('l0_generic.power_apply', side_effect=AssertionError('unchecked power')):
                with self.assertRaisesRegex(RuntimeError, LIMIT_ERROR):
                    _replay_live((1, 1), (None, 0), ((matrix, 1 << 96, ()),), 1)
            signed = ((2, -1, 0), (1, 0, 0), (0, 0, 1))
            self.assertEqual(_replay_live((1, 1), (None, None), ((signed, 1 << 96, ()),), 1), (1, 1))
        with numeric_budget(8, aggregate_bits=15):
            with self.assertRaisesRegex(RuntimeError, LIMIT_ERROR):
                _replay_live((1, 1), (None, None), ((matrix, 7, ()),), 1)

    def test_crossed_growth_in_replay_checks_only_required_outputs(self):
        matrix = ((0, 4, 0), (4, 0, 0), (0, 0, 1))
        cases = ((matrix, 5, ()),)
        self.assertIsNone(_replay_live((1, 0), (None, None), cases, 1, cap=8))
        self.assertEqual(_replay_live((1, 0), (None, None), cases, 1), (0, 1024))
        with numeric_budget(8):
            with patch('l0_generic.power_apply', side_effect=AssertionError('unchecked power')):
                self.assertEqual(_replay_live((1, 0), (None, 0), cases, 1), (0, 0))
                self.assertEqual(_replay_live((0, 0), (None, None), cases, 1), (0, 0))
                with self.assertRaisesRegex(RuntimeError, LIMIT_ERROR):
                    _replay_live((1, 0), (0, None), cases, 1)

    def test_component_executor_checks_the_joined_output(self):
        root = (Call(((0,), (), ()), (((1,), (), (2, 3)),)),
                Call(((4,), (), ()), (((5,), (), (6, 7)),)))
        pid, order = encode(root, index_to_name=True)
        initial = (1, 4, 0, 0, 1, 4, 0, 0)
        output = (0, 0, 4, 4, 0, 0, 4, 4)
        values = tuple(initial[v] for v in order)
        expected = tuple(output[v] for v in order)
        pool = Pool()
        plan = pool.analyze(pid)
        pool._hierarchy_costs = {}
        for part in plan.parts:
            entry = tuple(values[v] for v in part.local_to_global)
            mask = sum(1 << v for v, value in enumerate(entry) if value)
            key = part.word, 1, mask, max(entry).bit_length().bit_length()
            pool._hierarchy_costs[key] = (10_000_000, 10_000_000)
        with ThreadPoolExecutor(2) as executor:
            for engine in (None, executor):
                with numeric_budget(3, aggregate_bits=16):
                    self.assertEqual(plan.apply(values, 1, executor=engine), expected)
                with numeric_budget(3, aggregate_bits=15):
                    with self.assertRaisesRegex(RuntimeError, LIMIT_ERROR):
                        plan.apply(values, 1, executor=engine)
