"""Independent finite-mask checks for the conservative guarded facts engine."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import random
import unittest
from unittest.mock import patch

from d0 import Pool
from d0_guarded import Facts, Flow, GuardedD0, merge_snapshots


def accepts(mask, zeros, positive, negative):
    return (not mask & zeros and all(mask & p for p in positive) and
            all(not mask & a or not mask & b for a, b in negative))


class FactsTests(unittest.TestCase):
    def test_normalization_preserves_all_models_and_status_is_sound(self):
        rng = random.Random(19171)
        for n in range(1, 7):
            for _ in range(150):
                bound = 1 << n
                zeros = rng.randrange(bound)
                positive = tuple(rng.randrange(bound) for _ in range(rng.randrange(5)))
                negative = tuple((rng.randrange(bound), rng.randrange(bound))
                                 for _ in range(rng.randrange(5)))
                models = [m for m in range(bound) if accepts(m, zeros, positive, negative)]
                facts = Facts().refine(zeros=zeros, positive=positive, negative=negative)
                if facts is None:
                    self.assertFalse(models)
                    continue
                self.assertEqual([m for m in range(bound) if facts.accepts(m)], models)
                for support in range(bound):
                    status = facts.status(support)
                    if status is not None:
                        self.assertTrue(all(bool(m & support) == bool(status) for m in models))

    def test_double_negative_keeps_three_false_cases_together(self):
        facts = Facts().refine(negative=((1, 2),))
        self.assertEqual(facts.zeros, 0)
        self.assertEqual([m for m in range(4) if facts.accepts(m)], [0, 1, 2])
        self.assertEqual(facts.refine(positive=(1,)).zeros, 2)

    def test_overlap_and_positive_subset_propagate(self):
        facts = Facts().refine(negative=((3, 6),))
        self.assertEqual(facts, Facts(2, (), ((1, 4),)))
        self.assertEqual(facts.refine(positive=(1,)), Facts(6, (1,), ()))

    def test_nonlocal_contradiction_stays_unknown_without_sat(self):
        positive = (3, 12, 48)
        negative = ((1, 4), (2, 8), (4, 16), (8, 32), (1, 16), (2, 32))
        facts = Facts().refine(positive=positive, negative=negative)
        self.assertIsNotNone(facts)
        self.assertFalse(any(facts.accepts(m) for m in range(64)))

    def test_many_conditions_are_not_a_global_two_condition_limit(self):
        size = 1200
        positive = tuple(3 << (2*i) for i in range(size))
        negative = tuple((1 << (2*i), 2 << (2*i)) for i in range(size))
        facts = Facts().refine(positive=positive, negative=negative)
        self.assertEqual(len(facts.positive), size)
        self.assertEqual(len(facts.negative), size)
        self.assertTrue(facts.accepts(sum(1 << (2*i) for i in range(size))))


class SnapshotTests(unittest.TestCase):
    program = (((0,), (1, 2), (3,)), ((1,), (3,), (2,)), ((2,), (), (0,)))

    def test_snapshot_does_not_materialize_and_restore_only_checks_symbolic_claims(self):
        pool = Pool()
        flow = Flow(pool, self.program)
        g = GuardedD0(pool, flow)
        g.trajectory(15)
        self.assertEqual(len(pool._matrices), 0)
        before = flow.stats()
        snapshot = flow.snapshot(lambda _: self.fail('dense storage was forced'))
        with (patch.object(Flow, 'resolve', side_effect=AssertionError('face compilation')),
             patch.object(Flow, 'successor', side_effect=AssertionError('edge replay')),
              patch.object(Pool, '_matrix', side_effect=AssertionError('matrix cooking'))):
            restored = Flow.restore(pool, flow.object_identity, snapshot,
                                    lambda _: self.fail('unexpected matrix'))
        self.assertEqual(restored.stats(), before)
        self.assertEqual(restored.revision, 0)
        self.assertEqual(tuple(restored.trajectory(15).states), tuple(flow.trajectory(15).states))

    def test_merge_unions_both_explored_branches(self):
        pool = Pool()
        a, b = Flow(pool, self.program), Flow(pool, self.program)
        a.resolve(15)
        b.resolve(1)
        first = a.snapshot(lambda m: m.identity)
        second = b.snapshot(lambda m: m.identity)
        merged = merge_snapshots(first, second)
        flow = Flow.restore(pool, a.object_identity, merged, lambda _: None)
        self.assertEqual(set(flow._resolved), {1, 15})
        with patch.object(Flow, '_state', side_effect=AssertionError('known branch replay')):
            self.assertIsNotNone(flow.resolve(1))
            self.assertIsNotNone(flow.resolve(15))

    def test_numeric_certificate_and_products_survive_without_proof_replay(self):
        pool = Pool()
        flow = Flow(pool, self.program)
        expected = GuardedD0(pool, flow).apply((2, 3, 5, 7), 37)
        matrices = {m.identity: m for m in pool._matrices.values()}
        snapshot = flow.snapshot(lambda m: m.identity)
        restored = Flow.restore(pool, flow.object_identity, snapshot, matrices.__getitem__)
        with patch.object(Facts, 'status', side_effect=AssertionError('hot proof replay')):
            self.assertEqual(GuardedD0(pool, restored).apply((2, 3, 5, 7), 37), expected)

    def test_time_zero_and_all_zero_values_need_no_dense_matrices(self):
        pool = Pool()
        flow = Flow(pool, self.program)
        g = GuardedD0(pool, flow)
        self.assertEqual(g.apply((3, 0, 0, 0), 0), (3, 0, 0, 0))
        self.assertIsNone(flow.root)
        self.assertEqual(g.apply((0, 0, 0, 0), 10**300), (0, 0, 0, 0))
        self.assertEqual(len(pool._matrices), 0)

    def test_initial_zero_is_implicit_and_legacy_zero_restores_without_nodes(self):
        pool = Pool()
        flow = Flow(pool, self.program)
        self.assertEqual(flow.first_zero(0, 0), 0)
        self.assertEqual(flow.zeros, {})
        self.assertFalse(flow.nodes)
        self.assertIsNone(flow.root)
        snapshot = flow.snapshot(lambda _: self.fail('unexpected matrix'))
        restored = Flow.restore(pool, flow.object_identity, snapshot,
                                lambda _: self.fail('unexpected matrix'))
        self.assertEqual(restored.zeros, {})
        # Old sessions may contain the universal proof explicitly. Retain it
        # when loading; new queries do not need to create or remove records.
        legacy = snapshot[:8]+(((0, 0, 0),),)+snapshot[9:]
        restored = Flow.restore(pool, flow.object_identity, legacy,
                                lambda _: self.fail('unexpected matrix'))
        self.assertEqual(restored.zeros, {(0, 0): 0})
        self.assertEqual(restored.first_zero(0, 0), 0)
        self.assertEqual(restored.zeros, {(0, 0): 0})
        for bad in (((1, 0, 0),), ((1, 0, 1),), ((0, 0, None),)):
            damaged = snapshot[:8]+(bad,)+snapshot[9:]
            with self.assertRaises(ValueError):
                Flow.restore(pool, flow.object_identity, damaged, lambda _: None)

    def test_swapped_branches_are_rejected_without_numeric_or_mask_evaluation(self):
        pool = Pool()
        flow = Flow(pool, (((0,), (1,), (2,)),))
        flow.resolve(1)
        flow.resolve(7)
        snapshot = flow.snapshot(lambda _: None)
        states = list(snapshot[4])
        root = list(states[snapshot[1]])
        root[3], root[4] = root[4], root[3]
        states[snapshot[1]] = tuple(root)
        damaged = snapshot[:4]+(tuple(states), (),)+snapshot[6:]
        with patch.object(Flow, 'resolve', side_effect=AssertionError('mask evaluation')):
            with self.assertRaises(ValueError):
                Flow.restore(pool, flow.object_identity, damaged, lambda _: None)

    def test_sparse_matrix_validation_checks_values_missing_and_extra_entries(self):
        pool = Pool()
        flow = Flow(pool, (((0,), (1,), (2,)),))
        matrix = GuardedD0(pool, flow).matrix_for(3)
        snapshot = flow.snapshot(lambda _: 0)
        for i, j, value in ((0, 0, 1), (1, 1, 0), (2, 0, 2**90)):
            damaged = [list(map(int, row)) for row in matrix]
            damaged[i][j] = value
            wrong = pool._matrix(damaged)
            with self.assertRaises(ValueError):
                Flow.restore(pool, flow.object_identity, snapshot, lambda _: wrong)

    def test_restore_interns_sparse_row_atoms_without_a_runtime_registry(self):
        from d0_binary import tree_pack, tree_unpack
        program = tuple(((3*i,), (3*i+1,), (3*i+2,)) for i in range(8))
        flow = Flow(Pool(), program)
        for pattern in (0, 1):
            flow.resolve(sum(1 << j for j in range(24)
                             if j % 3 == 0 or j % 3 == 1 and j//3 % 2 == pattern))
        snapshot = tree_unpack(tree_pack(flow.snapshot(lambda _: None)))
        pool = Pool()
        restored = Flow.restore(pool, flow.object_identity, snapshot, lambda _: None)
        identities = {}
        for rows in pool._guard_rows:
            for row in rows:
                identities.setdefault(row, set()).add(id(row))
        self.assertTrue(all(len(objects) == 1 for objects in identities.values()))
        self.assertFalse(hasattr(restored, 'row_atoms'))


if __name__ == '__main__':
    unittest.main()
