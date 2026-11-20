"""Independent oracles for rectangular transients and row-gather tails."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import random
import unittest
from unittest.mock import patch

from d0 import Pool
from pid import encode
from test_d0_guarded import (identity, literal, mask_of, matvec, matrix_tuple,
                            multiply, ordered_power)
from test_d0_sqlite import Native
from test_finite_d0 import (CHAIN, L0D0, boolean_pass, cook_case, periodic_case,
                            zero_oracle)
from test_nonrenewable import rotation


TRANSIENT = ((0, 0, 0), (1, 0, 0), (0, 1, 1))
NILPOTENT = ((0, 0, 0), (1, 0, 0), (0, 1, 0))
GROWING = ((0, 0, 0, 0), (1, 0, 0, 0),
           (0, 1, 1, 1), (1, 0, 1, 2))
FANOUT_PREFIX = ((1, 0, 1), (1, 0, 0), (0, 0, 0))
DENSE_FINITE = (((0,), (), (1, 2)), ((1,), (), (0, 2)),
                ((2,), (), (0, 1)), ((3,), (4,), (0,)))


def power_oracle(matrix, count):
    """Plain integer matrix multiplication, with no engine fast-path helper."""
    answer, base = identity(len(matrix)), tuple(tuple(row) for row in matrix)
    while count:
        if count & 1:
            answer = multiply(base, answer)
        count >>= 1
        if count:
            base = multiply(base, base)
    return answer


def rectangular_oracle(matrix):
    """Structural zero-row elimination, proved independently of quantities."""
    active, count = tuple(range(len(matrix))), 0
    while True:
        following = tuple(i for i in active if any(matrix[i][j] for j in active))
        if following == active:
            power = power_oracle(matrix, count)
            return count, active, tuple(power[i] for i in active), tuple(
                tuple(matrix[i][j] for j in active) for i in active)
        active, count = following, count+1


def gather_matrix(mapping):
    return tuple(tuple(int(j == source) for j in range(len(mapping))) for source in mapping)


def gather_oracle(mapping, count):
    """Binary composition of a row map; handles cycles, trees and fanout."""
    answer, base = tuple(range(len(mapping))), tuple(mapping)
    while count:
        if count & 1:
            answer = tuple(base[i] for i in answer)
        count >>= 1
        if count:
            base = tuple(base[i] for i in base)
    return answer


def matrix_zeros(matrix, initial, variable):
    states, current, time = set(), initial, 0
    while current not in states:
        if not current & (1 << variable):
            return time
        states.add(current)
        current = sum(1 << i for i, row in enumerate(matrix)
                      if any(value and current & (1 << j) for j, value in enumerate(row)))
        time += 1
    return None


def finite_fanout_case(periods=(3, 5)):
    """Three separated critical passes, then a fanout tree and two clocks."""
    rows, values, following, cycles = [], {0: 7, 1: 0, 2: 0, 3: 0, 1000: 11}, 4, []
    for period in periods:
        positions = tuple(range(following, following+period))
        scratch = following+period
        following = scratch+1
        cycles.append((positions, scratch))
        values.update({v: int(i == 1) for i, v in enumerate(positions)})
        values[scratch] = 0
        rows.extend(rotation(positions, scratch))
    prefix = (((0,), tuple(p[0] for p, _ in cycles), (1,)),
              ((1000,), (2,), (0,)), ((2,), (), ()),
              ((1,), (), (2, 3)), ((3,), (), (1,)))
    return prefix+tuple(rows), values


def cases():
    result = [("chain", CHAIN, {0: 2, 1: 0, 2: 3, 3: 5, 4: 7, 7: 1})]
    for periods, residues, name in (((3, 5), (2, 4), "CRT3_5"),
            ((11, 13), (10, 12), "CRT11_13"), ((4, 6), (3, 0), "NEVER")):
        raw, initial, _ = periodic_case(periods, residues)
        result.append((name, raw, initial))
    raw, initial = finite_fanout_case()
    result.append(("finite_fanout", raw, initial))
    return result


class HotD0Tests(unittest.TestCase):
    def test_sparse_profiles_and_equal_phase_graphs_share_storage(self):
        import d0_hot
        pool = Pool()
        matrix = pool._matrix(TRANSIENT)
        self.assertIs(d0_hot.sparse_rows(matrix), matrix.scalar_rows)
        predecessor = (1, 2, 0, -1)
        first = d0_hot.shared_paths(pool, predecessor)
        second = d0_hot.shared_paths(pool, tuple(list(predecessor)))
        self.assertIs(first, second)
        self.assertEqual(sum(len(path) for path, _ in first[1]), len(predecessor))
        self.assertEqual(len(pool._gather_paths), 1)

    def test_transient_profile_is_rectangular_and_short_horizon_stays_lazy(self):
        from d0_hot import transient
        for raw in (TRANSIENT, NILPOTENT, GROWING, FANOUT_PREFIX):
            pool = Pool()
            matrix = pool._matrix(raw)
            k, indices, prefix, core = rectangular_oracle(raw)
            before = pool.stats()
            with patch("d0._Matrix.product", side_effect=AssertionError("rectangular profile built full matrix powers")):
                self.assertIsNone(transient(matrix, k-1))
                self.assertEqual(matrix.transient[:2], (k, indices))
                self.assertIsNone(matrix.transient[2])
                self.assertEqual(matrix.transient[3], None if indices else ())
                profile = transient(matrix, k)
            self.assertEqual(profile[:2], (k, indices))
            if indices:
                self.assertEqual(matrix_tuple(profile[2].array), core)
                dense = tuple(tuple(dict(row).get(j, 0) for j in range(len(raw))) for row in profile[3])
                self.assertEqual(dense, prefix)
                self.assertEqual(len(profile[3]), len(indices))
                self.assertLess(len(indices), len(raw))
            else:
                self.assertEqual(profile[2:], (None, ()))
            self.assertEqual(pool.stats()["matrix_products"], before["matrix_products"])

    def test_rectangular_oracle_and_public_values_for_every_small_mask(self):
        for matrix in (TRANSIENT, NILPOTENT, GROWING, FANOUT_PREFIX):
            k, indices, prefix, core = rectangular_oracle(matrix)
            engine = Pool().from_matrix(matrix)
            for initial in range(1 << len(matrix)):
                values = tuple((v+1)*int(bool(initial & (1 << v))) for v in range(len(matrix)))
                for count in sorted({0, 1, max(0, k-1), k, k+1, 17}):
                    expected = matvec(power_oracle(matrix, count), values)
                    self.assertEqual(engine.apply(values, count), expected)
                    self.assertEqual(engine.mask_after(initial, count), mask_of(expected))
                    if count >= k:
                        live = matvec(power_oracle(core, count-k), matvec(prefix, values))
                        wanted = [0]*len(matrix)
                        for i, value in zip(indices, live):
                            wanted[i] = value
                        self.assertEqual(tuple(wanted), expected)
                for variable in range(len(matrix)):
                    self.assertEqual(engine.first_zero(initial, variable), matrix_zeros(matrix, initial, variable))

    def test_transient_prefix_respects_quota_without_discarding_a_fitting_state(self):
        from d0_small_power import NumericLimitExceeded, numeric_budget

        raw = ((0, 0, 0, 0), (1, 0, 0, 0), (0, 0, 16, 0), (0, 1, 0, 1))
        small, large = (1, 0, 0, 1), (1, 0, 1, 4)
        power = power_oracle(raw, 2)
        for limit, aggregate in ((8, 256), (9, 13)):
            with self.subTest(limit=limit, aggregate=aggregate):
                engine = Pool().from_matrix(raw)
                with numeric_budget(limit, aggregate_bits=aggregate):
                    self.assertEqual(engine.apply(small, 2), matvec(power, small))
                    self.assertIsNone(engine.kernel.transient[3])
                    with self.assertRaises(NumericLimitExceeded):
                        engine.apply(large, 2)
                with numeric_budget(9):
                    self.assertEqual(engine.apply(large, 2), matvec(power, large))
                    self.assertIsNotNone(engine.kernel.transient[3])
                with numeric_budget(limit, aggregate_bits=aggregate):
                    self.assertEqual(engine.apply(small, 2), matvec(power, small))
                    with self.assertRaises(NumericLimitExceeded):
                        engine.apply(large, 2)

    def test_numeric_overflow_in_sparse_totals_has_the_quota_exception(self):
        from d0_guarded import _add
        from d0_hot import _Scatter, row_dot
        from d0_small_power import NumericLimitExceeded, numeric_budget
        from resources import _debit

        terms, values = ((0, 1), (1, 1)), (7, 1)
        queries = (
            ('row', lambda: row_dot(terms, values)),
            ('scatter', lambda: _Scatter((0, 0)).apply(values, 1)),
            ('guard', lambda: _add(((0, 7),), ((0, 1),))),
            ('resource', lambda: _debit(terms, values, 3)),
        )
        with numeric_budget(3):
            for name, query in queries:
                with self.subTest(name=name), self.assertRaises(NumericLimitExceeded):
                    query()

    def test_rectangular_boundary_with_arbitrary_precision_values(self):
        for matrix in (TRANSIENT, NILPOTENT, GROWING, FANOUT_PREFIX):
            engine = Pool().from_matrix(matrix)
            values = tuple(2**(129+v)+v for v in range(len(matrix)))
            k = rectangular_oracle(matrix)[0]
            for count in (0, 1, k, k+1, 31):
                self.assertEqual(engine.apply(values, count), matvec(power_oracle(matrix, count), values))

    def test_unit_gather_fanout_and_trees_for_all_masks_and_huge_T(self):
        for mapping in ((0,), (1, 0), (1, 2, 0), (1, 2, 2, 1), (1, 2, 0, 1, 3, 4)):
            matrix = gather_matrix(mapping)
            engine = Pool().from_matrix(matrix)
            for initial in range(1 << len(mapping)):
                values = tuple((2**129+v)*int(bool(initial & (1 << v))) for v in range(len(mapping)))
                for count in (0, 1, 2, 7, 10**100+23):
                    selected = gather_oracle(mapping, count)
                    expected = tuple(values[v] for v in selected)
                    self.assertEqual(engine.apply(values, count), expected)
                    self.assertEqual(engine.mask_after(initial, count), mask_of(expected))

    def test_finite_fusion_preserves_event_boundaries_and_first_zeros(self):
        rng = random.Random(2026102101)
        for name, raw, initial in cases():
            engine, program, values, _ = cook_case(raw, initial)
            inputs = [values, tuple(3*v for v in values)]
            inputs += [tuple(rng.randrange(4) for _ in values) for _ in range(3)]
            for selected in inputs:
                initial_mask = mask_of(selected)
                for count in (0, 1, 2, 3, 13, 14, 15, 16, 29, 30, 31, 33):
                    with self.subTest(case=name, values=selected, count=count):
                        expected = literal(program, selected, count)
                        self.assertEqual(engine.apply(selected, count), expected)
                        self.assertEqual(engine.mask_after(initial_mask, count), mask_of(expected))
                for variable in range(engine.width):
                    self.assertEqual(engine.first_zero(initial_mask, variable),
                                     zero_oracle(program, initial_mask, variable))

    def test_fused_unit_tail_accepts_many_T_without_exponent_operator_growth(self):
        from d0_hot import permutation_paths
        self.assertIsNone(permutation_paths((0, 0)))
        self.assertIsNone(permutation_paths((1, 2, 0, 1)))
        for name, raw, initial in cases():
            if name in ("chain", "finite_fanout"):
                continue
            engine, program, values, _ = cook_case(raw, initial)
            engine.apply(values, 10**100+23)
            finite = engine.finite_plan()
            self.assertTrue(finite.fusions)
            self.assertTrue(any(value is not None for value in finite.fusions.values()))
            before = engine.pool.stats()
            inventory = (len(finite.fusions), len(finite.prefixes), len(engine.pool._products))
            with patch("d0._Matrix.product", side_effect=AssertionError("unit tail composed full matrix")), \
                    patch("d0._Matrix.power", side_effect=AssertionError("unit tail powered a query matrix")):
                for count in range(200, 240):
                    self.assertEqual(engine.apply(values, count), literal(program, values, count))
            self.assertEqual((len(finite.fusions), len(finite.prefixes), len(engine.pool._products)), inventory)
            for field in ("matrices", "matrix_products", "nodes", "successor_computations"):
                self.assertEqual(engine.pool.stats()[field], before[field], (name, field))

    def test_fanout_fusion_falls_back_and_hot_first_zero_does_not_repeat_events(self):
        import finite_d0
        raw, initial = finite_fanout_case()
        engine, program, values, _ = cook_case(raw, initial)
        engine.apply(values, 45)
        finite = engine.finite_plan()
        self.assertTrue(any(value is None for value in finite.fusions.values()))
        mask = mask_of(values)
        expected = tuple(engine.first_zero(mask, v) for v in range(engine.width))
        self.assertEqual(expected, tuple(zero_oracle(program, mask, v) for v in range(engine.width)))
        before = dict(finite.zeros)
        with patch.object(finite_d0.FinitePlan, "_first_zero", side_effect=AssertionError("cached first zero traversed events")):
            self.assertEqual(tuple(engine.first_zero(mask, v) for v in range(engine.width)), expected)
        self.assertEqual(finite.zeros, before)

    def test_public_wrappers_validate_input_only_once(self):
        import d0
        original = d0._vector
        for name, raw, initial in cases():
            engine, _, values, _ = cook_case(raw, initial)
            for operation in (engine.apply, engine.evaluate):
                calls = []
                def check(values, size):
                    calls.append(size)
                    return original(values, size)
                with patch("d0._vector", side_effect=check), patch("d0_guarded._vector", side_effect=check):
                    result = operation(values, 31)
                self.assertEqual(len(calls), 1, (name, operation.__name__, calls))

    def test_analysis_validates_cold_and_warm_inputs_before_identity_fast_path(self):
        raws = (tuple((sources, (), targets) for sources, _, targets in CHAIN), CHAIN)
        for raw in raws:
            number, labels = encode(raw, limits=L0D0)
            for warm in (False, True):
                plan = Pool().analyze(number, L0D0)
                values = tuple(v+1 for v in range(plan.width))
                if warm:
                    plan.apply(values, 31)
                before = plan.pool.stats()
                bad = [(-1,)+values[1:], (True,)+values[1:], (1.0,)+values[1:], values[:-1]]
                for operation in (plan.apply, plan.apply_d0, plan.evaluate, plan.evaluate_known):
                    for value in bad:
                        with self.subTest(raw=raw, warm=warm, operation=operation.__name__, value=value), \
                                self.assertRaises((TypeError, ValueError)):
                            operation(value, 31)
                self.assertEqual(plan.pool.stats(), before)

    def test_analysis_evaluate_cold_and_warm_validates_only_once(self):
        import d0
        original = d0._vector
        raw = tuple((sources, (), targets) for sources, _, targets in CHAIN)
        number = encode(raw, limits=L0D0)[0]
        for warm in (False, True):
            plan = Pool().analyze(number, L0D0)
            values = tuple(v+1 for v in range(plan.width))
            if warm:
                plan.apply(values, 31)
            for operation in (plan.apply, plan.apply_d0, plan.evaluate, plan.evaluate_known):
                calls = []
                def check(values, size):
                    calls.append(size)
                    return original(values, size)
                with patch("d0._vector", side_effect=check), patch("d0_guarded._vector", side_effect=check), \
                        patch("components._vector", side_effect=check):
                    operation(values, 31)
                self.assertEqual(len(calls), 1, (warm, operation.__name__, calls))


class NativeHotD0Tests(unittest.TestCase):
    def test_matrix_values_and_zeros_against_independent_integer_oracle(self):
        with Native() as native:
            for matrix in (TRANSIENT, NILPOTENT, GROWING, FANOUT_PREFIX,
                           gather_matrix((1, 2, 0, 1, 3, 4))):
                handle = native.matrix(matrix)
                for initial in range(1 << len(matrix)):
                    values = tuple((2**129+v)*int(bool(initial & (1 << v))) for v in range(len(matrix)))
                    for count in (0, 1, 2, 3, 17):
                        expected = matvec(power_oracle(matrix, count), values)
                        self.assertEqual(native.apply(handle, values, count), expected)
                        self.assertEqual(native.request(f"mask {handle} {initial} {count}")["mask"], mask_of(expected))
                    for variable in range(len(matrix)):
                        self.assertEqual(native.request(f"firstzero {handle} {initial} {variable}")["step"],
                                         matrix_zeros(matrix, initial, variable))

    def test_finite_fusion_values_and_stops(self):
        with Native() as native:
            for name, raw, initial in cases():
                engine, program, values, _ = cook_case(raw, initial)
                handle = native.request(f"cook {engine.pid} 0 0 - -")["id"]
                for count in (0, 1, 2, 14, 15, 16, 29, 30, 31, 33):
                    expected = literal(program, values, count)
                    self.assertEqual(native.apply(handle, values, count), expected, name)


if __name__ == "__main__":
    unittest.main()
