"""Structural NEVER proofs avoid an unrelated orbit, preserving requested dates."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from components import remember_flat
import d0
from d0 import Pool, Support
from d0_guarded import Flow, GuardedD0
from finite_d0 import get_plan
from pid import Limits, encode
from test_d0_sqlite import Native


HERE = Path(__file__).resolve().parents[1]
MATRIX = ((1, 1, 0), (0, 0, 0), (0, 1, 0))
WORD = (((0,), (1,), (2,)), ((1,), (), ()))


class UniversalNeverTests(unittest.TestCase):
    def test_nonconsumed_date_leaves_a_cold_uniform_component_uncooked(self):
        limits = Limits(max_depth=0, max_deltas=0)
        pid, _ = encode((((0,), (), (1,)),), limits=limits)
        pool = Pool()
        analysis = pool.analyze(pid, limits)
        self.assertIsNone(analysis.parts[0].word.prepared)
        self.assertIsNone(analysis.first_zero((3, 5), 1))
        self.assertEqual(analysis.first_zero_global((3, 5), 1).status, 'NEVER')
        self.assertIsNone(analysis.parts[0].word.prepared)
        self.assertEqual(pool._matrices, {})
        self.assertEqual(analysis.first_zero((3, 5), 0), 1)

    def test_uniform_self_diagonal_needs_only_the_requested_date(self):
        pool = Pool()
        engine = pool.from_matrix(MATRIX)
        with patch.object(Support, '_populate', side_effect=AssertionError('unrelated orbit')):
            self.assertIsNone(engine.first_zero(7, 0))
            self.assertIsNone(engine.first_zero(7, 0))
        self.assertEqual(engine.support.zeros, {})
        self.assertEqual(engine.support.nodes, {})
        self.assertEqual(engine.first_zero(7, 1), 1)
        self.assertEqual(engine.first_zero(7, 2), 2)

    def test_unconsumed_guarded_variable_needs_no_symbolic_root(self):
        flow = Flow(Pool(), WORD, 3)
        with (patch.object(Flow, '_state', side_effect=AssertionError('unrelated compiler')),
              patch.object(Support, '_populate', side_effect=AssertionError('unrelated orbit'))):
            self.assertIsNone(flow.first_zero(7, 2))
            self.assertIsNone(flow.first_zero(7, 2))
        self.assertIsNone(flow.root)
        self.assertEqual(flow.states, {})
        self.assertEqual(flow.nodes, {})
        self.assertEqual(flow.zeros, {})
        self.assertEqual(flow.first_zero(7, 1), 1)

    def test_finite_d0_does_not_store_an_unconsumed_never_for_every_mask(self):
        pool = Pool()
        flow = Flow(pool, WORD, 3)
        engine = GuardedD0(pool, flow)
        plan = get_plan(remember_flat(pool, WORD, 3, engine))
        self.assertIsNotNone(plan)
        for mask in range(8):
            self.assertEqual(plan.first_zero(mask, 2), None if mask & 4 else 0)
        self.assertEqual(plan.zeros, {})
        self.assertEqual(plan.first_zero(7, 1), 1)
        # Explicit old entries remain, even though new requests need no record.
        plan.zeros[7, 2] = None
        self.assertIsNone(plan.first_zero(7, 2))
        self.assertIn((7, 2), plan.zeros)

    def test_input_validation_precedes_universal_shortcuts(self):
        owners = (Pool().from_matrix(MATRIX).support, Flow(Pool(), WORD, 3))
        for owner in owners:
            for mask, variable in ((8, 2), (7, 3), (-1, 2), (7, -1)):
                with self.subTest(mask=mask, variable=variable), self.assertRaises(ValueError):
                    owner.first_zero(mask, variable)
            for mask, variable in ((True, 2), (7, True)):
                with self.subTest(mask=mask, variable=variable), self.assertRaises(TypeError):
                    owner.first_zero(mask, variable)

    def test_structural_never_sqlite_accepts_no_node_but_no_finite_date(self):
        build = HERE/'build'
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=build, prefix='universal-zero-') as folder:
            for guarded in (False, True):
                path = Path(folder)/('guarded.sqlite3' if guarded else 'uniform.sqlite3')
                pool = Pool()
                if guarded:
                    owner = Flow(pool, WORD, 3)
                    pool._guard_flows[WORD, 3] = owner
                    variable = 2
                else:
                    owner = pool.from_matrix(MATRIX).support
                    variable = 0
                owner.zeros[7, variable] = None
                pool.save(path)
                with (patch.object(Support, '_populate', side_effect=AssertionError('orbit on LOAD')),
                      patch.object(d0._Matrix, 'product', side_effect=AssertionError('product on LOAD'))):
                    loaded = Pool(path)
                    result = (next(iter(loaded._guard_flows.values())) if guarded else
                              loaded.from_matrix(MATRIX).support)
                    self.assertEqual(result.zeros, {(7, variable): None})
                    self.assertIsNone(result.first_zero(7, variable))
                    self.assertEqual(result.nodes, {})
                    if guarded:
                        self.assertIsNone(result.root)
                loaded.save(path)
                again = Pool(path)
                result = (next(iter(again._guard_flows.values())) if guarded else
                          again.from_matrix(MATRIX).support)
                self.assertEqual(result.zeros, {(7, variable): None})
                for wrong, answer in ((variable, 1), (1, None)):
                    bad = Path(folder)/f'bad-{guarded}-{wrong}-{answer}.sqlite3'
                    source = Pool()
                    if guarded:
                        owner = Flow(source, WORD, 3)
                        source._guard_flows[WORD, 3] = owner
                    else:
                        owner = source.from_matrix(MATRIX).support
                    owner.zeros[7, wrong] = answer
                    source.save(bad)
                    with self.assertRaises(ValueError):
                        Pool(bad)

    def test_native_preserves_structural_never_with_no_nodes(self):
        build = HERE/'build'
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=build, prefix='universal-zero-native-') as folder:
            for guarded in (False, True):
                path = Path(folder)/f'proof-{guarded}.sqlite3'
                pool = Pool()
                if guarded:
                    owner = Flow(pool, WORD, 3)
                    pool._guard_flows[WORD, 3] = owner
                    variable = 2
                else:
                    owner = pool.from_matrix(MATRIX).support
                    variable = 0
                owner.zeros[7, variable] = None
                pool.save(path)
                with Native() as native:
                    native.request('load '+json.dumps(path.as_posix()))
                    self.assertEqual(native.request('stats')['nodes'], 0)
                    native.request('save '+json.dumps(path.as_posix()))
                loaded = Pool(path)
                result = (next(iter(loaded._guard_flows.values())) if guarded else
                          loaded.from_matrix(MATRIX).support)
                self.assertEqual(result.zeros, {(7, variable): None})
                self.assertEqual(result.nodes, {})


if __name__ == '__main__':
    unittest.main()
