import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import unittest
from random import Random
from unittest.mock import patch

from d0_binary import tree_pack, tree_unpack
from l0_bounds import classify, finite_horizon
from l0_clocks import certify, identity, matvec, power_apply, scalar_sum
from l0_generic import GenericPlan, merge_snapshots
from l0_words import (Leaf, Ledger, Limits, Store, compile_leaf, leaf_cost, normalize_proof_snapshot,
                      merge_proof_snapshots)


def static_routes(test):
    """Exercise a specific cached route independently of the query-local probe."""
    return patch.object(GenericPlan, 'dynamic', False)(test)


def oracle(rows, values, horizon, stop=None):
    x = list(values)
    if stop is not None and not x[stop]:
        return tuple(x), 0, 0
    for t in range(horizon):
        for sources, guards, targets in rows:
            if all(x[v] > 0 for v in guards):
                q = min(x[v] for v in sources)
                for v in sources:
                    x[v] -= q
                for v in targets:
                    x[v] += q
        if stop is not None and not x[stop]:
            return tuple(x), t+1, t+1
    return tuple(x), horizon, None


def random_rows(rng, n):
    rows = []
    for _ in range(rng.randrange(1, 10)):
        choices = list(range(n))
        rng.shuffle(choices)
        ns = rng.randrange(1, min(2, n)+1)
        sources = tuple(choices[:ns])
        choices = choices[ns:]
        ng = rng.randrange(min(2, len(choices))+1)
        guards = tuple(choices[:ng])
        choices = choices[ng:]
        targets = tuple(choices[:rng.randrange(min(2, len(choices))+1)])
        rows.append((sources, guards, targets))
    return tuple(rows)


class GenericExactTests(unittest.TestCase):
    def test_random_full_and_bounded(self):
        rng = Random(2026102201)
        for _ in range(3000):
            n = rng.randrange(2, 9)
            rows = random_rows(rng, n)
            values = tuple(rng.randrange(20) for _ in range(n))
            horizon, stop = rng.randrange(300), rng.randrange(n)
            expected = oracle(rows, values, horizon, stop)
            plan = GenericPlan(rows, n)
            actual = plan.run(values, horizon, stop)
            self.assertEqual((actual.values, actual.steps, actual.first_zero), expected)
            bounded = plan.run_bounded(values, horizon, stop)
            self.assertEqual(bounded.status == 'FOUND', expected[2] is not None)
            if expected[2] is not None:
                self.assertEqual(bounded.steps, expected[2])

    def test_core_bounded_independent_of_horizon(self):
        rows = (((0, 1), (), (2, 3)), ((2,), (), (0, 1)))
        plan = GenericPlan(rows, 4)
        cert = plan.certificate()
        self.assertEqual(cert.kind, 'CORE_BOUNDED')
        self.assertEqual(cert.initial((1, 1, 0, 0)), 2)
        huge = (1 << 8192)+97
        result = plan.run((1, 1, 0, 0), huge)
        self.assertEqual(result.values, (1, 1, 0, huge))
        self.assertEqual(plan.run_bounded((1, 1, 0, 0), huge, 0).status, 'NEVER')

    def test_dead_growth_and_surviving_big(self):
        rows = (((0, 1), (), (2,)), ((3,), (), (4, 5)),
                ((4,), (), (3,)), ((5,), (), (3,)),
                ((3,), (1,), ()), ((2,), (), (1,)))
        n = (1 << 4096)+31337
        values = (n, 1, 0, 1, 0, 0, n*n)
        plan = GenericPlan(rows, 7)
        self.assertEqual(plan.run(values, n+1).values, (0, 1, 0, 0, 0, 0, n*n))
        answer = plan.run_bounded(values, n+1, 3)
        self.assertEqual((answer.status, answer.steps), ('FOUND', n+1))
        saved = tree_unpack(tree_pack(plan.export()))
        restored = GenericPlan.restore(rows, 7, saved)
        self.assertEqual(restored.run(values, n+1).values, (0, 1, 0, 0, 0, 0, n*n))
        merged = merge_snapshots(saved, restored.export(), rows, 7)
        self.assertEqual(GenericPlan.restore(rows, 7, merged).run_bounded(values, n+1, 3).steps, n+1)

    @static_routes
    def test_big_contexts_share_word_proofs_and_orbits(self):
        rows = (((0, 1), (), (2,)), ((3,), (), (4, 5)),
                ((4,), (), (3,)), ((5,), (), (3,)),
                ((3,), (1,), ()), ((2,), (), (1,)))
        plan = GenericPlan(rows, 6)
        for initial in (1, 2000, 200000):
            answer = plan.run_bounded((1000, 1, 0, initial, 0, 0), 10000, 0)
            self.assertEqual((answer.status, answer.steps), ('FOUND', 1000))
        store = plan._calendar
        self.assertGreater(len(store.records), len(store._words))
        self.assertEqual(store.proof_calls, len(store._words))
        self.assertEqual(len({id(record.outputs) for record in store.records}), len(store._words))
        snapshot = tree_unpack(tree_pack(plan.export()))
        restored = GenericPlan.restore(rows, 6, snapshot)
        self.assertEqual(len(restored._calendar._words), len(store._words))
        for initial in (1, 2000, 200000):
            self.assertEqual(restored.run_bounded((1000, 1, 0, initial, 0, 0), 10000, 0).steps, 1000)

    @static_routes
    def test_rate_scope_never_claims_unbounded(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)),
                ((1,), (), (3, 4)), ((3,), (), (1,)), ((4,), (), (1,)))
        plan = GenericPlan(rows, 5)
        cert = plan.certificate()
        self.assertEqual(cert.method, 'rate')
        self.assertFalse(cert.global_bound)
        huge = (1 << 4096)+101
        result = plan.run_bounded((1, 3, 0, 0, 0), huge, 0)
        self.assertEqual(result.status, 'UP_TO')
        self.assertEqual(result.steps, huge)

    @static_routes
    def test_scoped_bound_with_repeated_exact_core_proves_never(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)),
                ((1,), (), (3, 4)), ((3,), (), (1,)), ((4,), (), (1,)),
                ((5,), (), (7, 8)), ((6,), (), (5,)), ((7,), (), (6,)))
        plan = GenericPlan(rows, 9, limits=Limits(nodes=0, bytes=0))
        self.assertEqual(plan.certificate().method, 'rate')
        huge = (1 << 4096)+101
        # The expansive u-mode is not excited. Sources5/6 swap every pass;
        # outside observer8 is BIG and monotone, but never fuels the core.
        values = (1, 0, 0, 0, 0, 1, 2, 0, huge*huge)
        for stop in (0, 5, 6):
            bounded = plan.run_bounded(values, huge, stop)
            self.assertEqual(bounded.status, 'NEVER')
            self.assertLess(bounded.steps, 10)
            self.assertEqual(plan.run(values, 129, stop).status, 'NEVER')
        snapshot = tree_unpack(tree_pack(plan.export()))
        restored = GenericPlan.restore(rows, 9, snapshot)
        self.assertEqual(restored.run_bounded(values, huge, 5).status, 'NEVER')

    @static_routes
    def test_shared_proofs_restore_before_plans(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        ledger = Ledger()
        a, b = GenericPlan(rows, 3, ledger=ledger), GenericPlan(rows, 3, ledger=ledger)
        for plan in (a, b):
            plan.run((1, 10**9, 0), 10000)
        self.assertEqual(a.store.bytes, b.store.bytes)
        snapshot = tree_unpack(tree_pack(ledger.snapshot()))
        reloaded = Ledger(snapshot[1], snapshot[2]).restore_snapshot(snapshot)
        for original in (b, a):
            restored = GenericPlan.restore(rows, 3, tree_unpack(tree_pack(original.export())), ledger=reloaded)
            before = restored.store.proof_calls
            self.assertEqual(restored.run((2, 10**9, 0), 10000).values, (2, 10**9-20000, 0))
            self.assertEqual(restored.store.proof_calls, before)

    def test_equivalent_words_share_immutable_numeric_knowledge(self):
        # The second word has an extra instruction whose source has already
        # been cleared. Its original-PC identity differs, its matrix does not.
        rows = (((0,), (), (1,)),)
        other = rows+(((0,), (2,), (1,)),)
        ledger = Ledger()
        stores = [Store(program, 3, ledger=ledger) for program in (rows, other)]
        leaves = [store.lookup((7, 1, 3)) for store in stores]
        self.assertIs(leaves[0].matrix, leaves[1].matrix)
        for store, leaf in zip(stores, leaves):
            store.clocks_for(leaf)
        self.assertEqual(stores[1].proof_calls, 0)
        for a, b in zip(leaves[0].outputs, leaves[1].outputs):
            self.assertIs(a, b)
        saved = tree_unpack(tree_pack(ledger.snapshot()))
        restored = Ledger(saved[1], saved[2]).restore_snapshot(saved)
        third = Store(other, 3, ledger=restored)
        leaf = third.lookup((4, 2, 9))
        third.clocks_for(leaf)
        self.assertEqual(third.proof_calls, 0)
        self.assertEqual(restored.snapshot(), saved)

    def test_rejected_clock_is_reused_and_leaves_positive_quota_available(self):
        bad = (((0,), (), (1, 2)), ((1,), (), (0,)), ((2,), (), (1,)))
        equivalent = bad+(((2,), (), (1,)),)
        good = (((0,), (), (1,)),)
        values = (4, 7, 2)

        ledger = Ledger(bytes=16384)
        store = Store(bad, 3, ledger=ledger)
        leaf = store.lookup(values)
        before = ledger.bytes, ledger.snapshot()
        self.assertIsNone(store.clocks_for(leaf))
        self.assertEqual((ledger.bytes, ledger.snapshot()), before)
        self.assertEqual(store.proof_calls, 1)
        self.assertGreater(ledger.rejected_clocks.bytes, 0)
        other = Store(equivalent, 3, ledger=ledger)
        self.assertIsNone(other.clocks_for(other.lookup(values)))
        self.assertEqual((other.proof_calls, other.proof_hits), (0, 1))

        # All positives fit with the failed proof absent from the ledger.
        # Before this change, the dead reader alone exhausted the balance.
        tight = Ledger(bytes=2950)
        store = Store(bad, 3, ledger=tight)
        self.assertIsNone(store.clocks_for(store.lookup(values)))
        admitted = Store(good, 3, ledger=tight)
        self.assertIsNotNone(admitted.clocks_for(admitted.lookup(values)))

    def test_runtime_clock_rejections_have_an_independent_bounded_cache(self):
        ledger = Ledger(bytes=64 << 10)
        store = Store((), 2, ledger=ledger)
        before = ledger.snapshot()
        for j in range(1, 80):
            leaf = Leaf(((j, 1), (1, 0)), (), ())
            self.assertIsNone(store.clocks_for(leaf))
            self.assertLessEqual(ledger.rejected_clocks.bytes, ledger.max_bytes//16)
            self.assertGreater(len(ledger.rejected_clocks.entries), 0)
        self.assertNotIn((((1, 1), (1, 0)), (1, 0), 2048), ledger.rejected_clocks.entries)
        self.assertEqual((ledger.bytes, ledger.snapshot()), (0, before))

    def test_discarded_date_trial_has_separate_pass_counts(self):
        from l0_dynamic import Outcome

        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        values, horizon, stop = (1, 20001, 0), 20000, 1
        plan = GenericPlan(rows, 3)
        plan.store  # The bounded query offers an optional, warm date trial.
        partial = Outcome(oracle(rows, values, 9)[0], 8, 'UP_TO', False,
                          {'literal_passes': 8, 'jumped_passes': 0})
        with patch.object(GenericPlan, '_probe_phase', return_value=partial) as probe:
            result = plan.run_bounded(values, horizon, stop)
        self.assertEqual(probe.call_count, 1)
        self.assertEqual((result.status, result.steps), ('UP_TO', horizon))
        self.assertEqual(result.stats['literal_passes']+result.stats['jumped_passes'], horizon)
        self.assertEqual(result.stats['probe_literal_passes'], 8)

    @static_routes
    def test_delayed_flat_reader_resumes_after_the_exact_prefix(self):
        from l0_flat import FlatPlan

        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        calls = []
        run = FlatPlan.run_bounded

        def trace(plan, state, left, stop):
            calls.append((state, left, stop))
            return run(plan, state, left, stop)

        for values, expected in (((1, 301, 0), ('UP_TO', 300)),
                                 ((1, 290, 0), ('FOUND', 290))):
            plan = GenericPlan(rows, 3)
            calls.clear()
            with (patch.object(GenericPlan, '_calendar_candidate', return_value=None),
                  patch.object(FlatPlan, 'run_bounded', trace)):
                result = plan.run_bounded(values, 300, 1)
            self.assertEqual((result.status, result.steps), expected)
            self.assertEqual(len(calls), 1)
            state, left, stop = calls[0]
            self.assertLess(left, 300)
            self.assertEqual((state, stop), (oracle(rows, values, 300-left)[0], 1))
            self.assertEqual(result.stats['literal_passes']+result.stats['jumped_passes'], result.steps)
            self.assertNotIn('probe_literal_passes', result.stats)

    def test_denied_leaf_does_not_retain_global_interned_forms(self):
        ledger = Ledger(nodes=0, bytes=0)
        store = Store((((0, 1), (), (2,)),), 3, ledger=ledger)
        self.assertIsNone(store.lookup((7, 3, 0)))
        self.assertEqual((ledger.nodes, ledger.bytes, ledger.proofs, ledger._intern),
                         (0, 0, {}, {}))

    def test_late_invalid_snapshot_leaves_shared_ledger_and_plan_unchanged(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        source = GenericPlan(rows, 3)
        source.run((17, 1234, 0), 1000)
        source.run_bounded((17, 1234, 0), 10**9, 1)
        self.assertTrue(source.prepare_flat(force=True))
        snapshot = source.export()
        ledger = Ledger()
        seed = Store((((0,), (), (1,)),), 3, ledger=ledger)
        seed.clocks_for(seed.lookup((3, 5, 7)))
        target = GenericPlan(rows, 3, ledger=ledger)
        before = (target.export(), ledger.snapshot(), ledger.nodes, ledger.bytes,
                  len(ledger._intern))
        with self.assertRaises(ValueError):
            target.load(snapshot[:4]+((2, (99,)),))
        self.assertEqual((target.export(), ledger.snapshot(), ledger.nodes, ledger.bytes,
                          len(ledger._intern)), before)
        target.load(snapshot)
        self.assertEqual(target.run((17, 1234, 0), 1000).values, (17, 0, 0))
        with self.assertRaises(ValueError):
            target.load(snapshot)

    def test_restore_keeps_the_charged_stop_prefix_in_its_mount(self):
        rows = (((0, 1), (2,), ()),) + (((3,), (0,), (4,)),)*20
        values = (17, 17, 1, 17, 0)
        base = Ledger.validate_base(16, 512, None)
        left, right = Ledger.from_base(base), Ledger.from_base(base)
        plan = GenericPlan(rows, len(values), ledger=left)
        snapshot = plan.export()

        answer = plan.run_bounded(values, 64, 0)
        self.assertEqual((answer.status, answer.steps), ('FOUND', 1))
        self.assertEqual(plan.export(), snapshot)
        prefix, charged = plan._stop_prefix, left.date_cache_bytes
        self.assertGreater(charged, 0)
        self.assertEqual(right.date_cache_bytes, 0)

        with self.assertRaises(ValueError):
            plan.load(snapshot[:4]+((2, (99,)),))
        self.assertIs(plan._stop_prefix, prefix)
        self.assertEqual(left.date_cache_bytes, charged)
        plan.load(snapshot)
        self.assertIs(plan._stop_prefix, prefix)
        self.assertEqual(plan.run_bounded(values, 64, 0), answer)
        self.assertEqual(left.date_cache_bytes, charged)
        restored = GenericPlan.restore(rows, len(values), snapshot, ledger=right)
        self.assertEqual(right.date_cache_bytes, 0)
        self.assertEqual(restored.run_bounded(values, 64, 0), answer)
        self.assertEqual(right.date_cache_bytes, charged)

    def test_allocation_zero_is_exact(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        plan = GenericPlan(rows, 3, limits=Limits(nodes=0, bytes=0))
        self.assertEqual(plan.run((1, 100, 0), 80).values, (1, 20, 0))
        self.assertEqual(plan.run_bounded((1, 100, 0), 120, 1).steps, 100)

    def test_numeric_leaves_share_matrices_rows_and_predicates(self):
        rows = (((0,), (1,), (2,)), ((2,), (3,), (0,)),
                ((0,), (), ()), ((2,), (), ()))
        store = Store(rows, 4)
        for a in (0, 1):
            for b in (0, 1):
                store.lookup((1, a, 2, b))
        self.assertEqual(len(store.leaves), 4)
        self.assertTrue(all(leaf.matrix is store.leaves[0].matrix for leaf in store.leaves))
        self.assertIs(store.leaves[0].predicates[0], store.leaves[1].predicates[0])
        self.assertTrue(all(type(value) is bool for leaf in store.leaves for value in leaf.decisions))
        self.assertEqual(store.bytes, sum(map(leaf_cost, store.leaves))+128*len(store.nodes))
        snapshot = tree_unpack(tree_pack(store.export()))
        restored = Store(rows, 4)
        restored.restore(snapshot)
        self.assertEqual(restored.export(), snapshot)
        self.assertEqual(restored.bytes, store.bytes)
        self.assertTrue(all(leaf.matrix is restored.leaves[0].matrix for leaf in restored.leaves))

    def test_bounded_probe_precedes_cooking_and_keeps_full_pass_dates(self):
        huge = (1 << 4096)+7
        first = GenericPlan((((0,), (), (1,)),), 2)
        restored = GenericPlan((((0,), (), (1,)), ((1,), (), (0,))), 2)
        with patch('l0_bounds.classify', side_effect=AssertionError('unnecessary cooking')):
            answer = first.run_bounded((7, 0), huge, 0)
            self.assertEqual((answer.status, answer.steps), ('FOUND', 1))
            self.assertEqual(answer.stats['literal_passes'], 1)
            # The selected variable is zero mid-pass, and restored before STOP.
            answer = restored.run_bounded((7, 0), huge, 0)
            self.assertEqual((answer.status, answer.steps), ('NEVER', 1))
            self.assertFalse(first._classified or restored._classified)
            self.assertIsNone(first._store)
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        for horizon in (64, huge):
            answer = GenericPlan(rows, 3).run_bounded((1, 2, 0), horizon, 1)
            self.assertEqual((answer.status, answer.steps), ('FOUND', 2))
            self.assertEqual(answer.stats.get('literal_passes', 0)+
                             answer.stats.get('jumped_passes', 0), 2)
        answer = GenericPlan(rows, 3).run_bounded((1, 1000, 0), 64, 1)
        self.assertEqual((answer.status, answer.steps), ('UP_TO', 64))
        self.assertEqual(answer.stats['literal_passes'], 64)


class SharedProofTests(unittest.TestCase):
    @staticmethod
    def record(matrix, row, bits=2048):
        clock = certify(matrix, row, max_bits=bits)
        return (matrix, row, bits, () if clock is None else
                (clock.warm, clock.period, clock.factor, clock.bases, clock.drifts))

    def test_compact_tables_and_legacy_restore_share_memory(self):
        n = 16
        a = identity(n)
        b = tuple(tuple(2*v for v in row) for row in a)
        records = tuple(self.record(m, r) for m in (a, b) for r in a)
        old = (1, 65536, 8 << 20, records)
        compact = normalize_proof_snapshot(old)
        self.assertEqual(compact[0], 2)
        self.assertLess(len(tree_pack(compact)), len(tree_pack(old))//8)
        self.assertEqual(normalize_proof_snapshot(compact), compact)
        first = Ledger().restore_snapshot(old)
        second = Ledger().restore_snapshot(tree_unpack(tree_pack(compact)))
        self.assertEqual(first.proofs, second.proofs)
        self.assertEqual(first.bytes, second.bytes)
        keys = sorted(second.proofs)
        self.assertIs(keys[0][0], keys[1][0])
        # The reader basis is one of the matrix rows, with one shared tuple.
        self.assertTrue(any(keys[0][1] is row for row in keys[0][0]))

    def test_lossless_union_profiles_and_negative_proofs(self):
        matrix = ((1, 0, 0), (1, 1, 0), (0, 1, 1))
        a = (1, 20, 30000, (self.record(matrix, (1, 0, 0)),))
        b = (1, 40, 20000, (self.record(matrix, (0, 0, 1)),))
        merged = merge_proof_snapshots(a, b)
        self.assertEqual(merged[1:3], (40, 30000))
        self.assertEqual(len(merged[6]), 2)
        restored = Ledger(40, 30000).restore_snapshot(merged)
        self.assertEqual(len(restored.proofs), 2)
        self.assertIn(None, restored.proofs.values())
        self.assertEqual(merge_proof_snapshots(merged, merged), merged)
        self.assertEqual(merge_proof_snapshots(a, b, (1, 50, 40000))[1:3],
                         (50, 40000))
        conflict = (1, 20, 30000, ((matrix, (1, 0, 0), 2048, ()),))
        with self.assertRaises(ValueError):
            merge_proof_snapshots(a, conflict)

    def test_malformed_tables_and_identity_are_rejected(self):
        matrix = ((2, 0), (0, 2))
        old = (1, 100, 100000, (self.record(matrix, (1, 0)),))
        good = normalize_proof_snapshot(old)
        corruptions = [
            good[:3]+(good[3]+((31, 37),),)+good[4:],
            good[:3]+(good[3]+(good[3][0],),)+good[4:],
            good[:6]+(((1000, 0, 2048, 1),),),
            good[:6]+(((0, 0, 2048, 1000),),),
        ]
        h, q, factor, bases, drifts = good[5][0]
        corruptions.append(good[:5]+(((h, q, factor+1, bases, drifts),),)+good[6:])
        for bad in corruptions:
            with self.subTest(snapshot=bad):
                ledger = Ledger(100, 100000)
                with self.assertRaises(ValueError):
                    ledger.restore_snapshot(bad)
                self.assertEqual((ledger.bytes, ledger.nodes, len(ledger.proofs)), (0, 0, 0))
        with self.assertRaises(ValueError):
            Ledger(100, 100000).restore_snapshot(
                (1, 100, 100000, ((identity(1), (1,), 2048, ()),)))


class ClockTests(unittest.TestCase):
    def test_huge_modular_sums_against_binary_pair_oracle(self):
        def independent(gain, count, modulus):
            total, power, subtotal, subpower = 0, 1, 1, gain % modulus
            while count:
                if count & 1:
                    total = (total+power*subtotal) % modulus
                    power = power*subpower % modulus
                count >>= 1
                if count:
                    subtotal = subtotal*(1+subpower) % modulus
                    subpower = subpower*subpower % modulus
            return total
        rng = Random(20261022213)
        for _ in range(500):
            bits = rng.choice((1, 2, 7, 31, 64, 257))
            modulus = (1 << bits) if rng.randrange(4) else rng.randrange(1, 1 << bits)
            gain = rng.getrandbits(rng.choice((0, 1, 8, 64, 257)))
            count = rng.getrandbits(rng.choice((0, 1, 7, 64, 257)))
            self.assertEqual(scalar_sum(gain, count, modulus), independent(gain, count, modulus))
        huge = (1 << 8192)+31337
        for bits in (1, 8, 64, 257, 4097):
            modulus = 1 << bits
            for gain in (2, 3, 4, 5, 17, (1 << 257)+7):
                self.assertEqual(scalar_sum(gain, huge, modulus), independent(gain, huge, modulus))

    def test_power_of_two_geometric_sum_uses_exact_shift(self):
        cases = [(1 << p, k) for p in (1, 8, 64, 257) for k in (0, 1, 64, 1024, 4096)]
        expected = [(pow(gain, count)-1)//(gain-1) for gain, count in cases]
        with patch('builtins.pow', side_effect=AssertionError('generic power for 2^p gain')):
            self.assertEqual([scalar_sum(gain, count) for gain, count in cases], expected)
        for (gain, count), value in zip(cases, expected):
            for modulus in (1, 2, 17, 65537):
                self.assertEqual(scalar_sum(gain, count, modulus), value % modulus)

    def test_unexcited_expansive_mode_does_not_build_its_power(self):
        matrix = ((2, 0, 0, 0), (0, 1, 0, 0), (0, 1, 1, 0), (0, 0, 1, 1))
        huge = (1 << 8192)+97
        self.assertEqual(power_apply(matrix, huge, (0, 1, 0, 0)),
                         (0, 1, huge, huge*(huge-1)//2))

    def test_geometric_modular_zero_residue(self):
        for gain in range(8):
            for k in range(50):
                for bits in range(8):
                    m = 1 << bits
                    self.assertEqual(scalar_sum(gain, k, m), scalar_sum(gain, k) % m)

    def test_universal_clock_against_literal_matrix(self):
        rng = Random(2026102202)
        checked = 0
        for _ in range(500):
            n = rng.randrange(2, 7)
            rows = random_rows(rng, n)
            x = tuple(rng.randrange(20) for _ in range(n))
            matrix = compile_leaf(rows, n, x).matrix
            for reader in identity(n):
                clock = certify(matrix, reader)
                if clock is None:
                    continue
                current = x
                for k in range(40):
                    if k >= clock.warm:
                        self.assertEqual(clock.value(x, k), sum(a*b for a, b in zip(reader, current)))
                        checked += 1
                    current = matvec(matrix, current)
        self.assertGreater(checked, 10000)


if __name__ == '__main__':
    unittest.main()
