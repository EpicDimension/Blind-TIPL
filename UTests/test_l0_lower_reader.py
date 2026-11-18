"""Sound optional lower readers, memoized once per globally certified Word."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import itertools
import random
from sys import getsizeof
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from d0_binary import tree_pack, tree_unpack
from l0_generic import GenericPlan, _lower_diagonal
from test_l0_generic import static_routes
from test_l0_global import CORE, RATE, SCOPED_FLAT


def original_pass(rows, initial):
    values = list(initial)
    for sources, guards, targets in rows:
        if any(not values[guard] for guard in guards):
            continue
        amount = min(values[source] for source in sources)
        for source in sources:
            values[source] -= amount
        for target in targets:
            values[target] += amount
    return tuple(values)


def clipped_reader(rows, width, variable):
    coefficients = [0]*width
    coefficients[variable] = 1
    for sources, guards, targets in reversed(rows):
        total = sum(coefficients[target] for target in targets)
        a = sources[0]
        if len(sources) == 1:
            coefficients[a] = (min(coefficients[a], bool(total)) if guards else int(bool(total)))
        else:
            b = sources[1]
            if variable == b:
                a, b = b, a
            coefficients[a] = min(coefficients[a], total)
            coefficients[b] = min(coefficients[b], total-coefficients[a])
    return tuple(coefficients)


class LowerReaderTests(unittest.TestCase):
    def test_boolean_parallel_readers_match_scalar_and_original_pc_lower_bound(self):
        rng = random.Random(202610221129)
        for _ in range(1600):
            width = rng.randrange(2, 13)
            rows = []
            for _ in range(rng.randrange(1, 26)):
                names = rng.sample(range(width), width)
                ns = rng.randrange(1, min(2, width)+1)
                ng = rng.randrange(min(2, width-ns)+1)
                nt = rng.randrange(min(2, width-ns-ng)+1)
                rows.append((tuple(names[:ns]), tuple(names[ns:ns+ng]), tuple(names[ns+ng:ns+ng+nt])))
            coefficients = [clipped_reader(rows, width, v) for v in range(width)]
            expected = sum(1 << v for v, reader in enumerate(coefficients) if reader[v])
            self.assertEqual(_lower_diagonal(rows, width), expected)
            consumed = tuple(sorted({v for sources, _, _ in rows for v in sources}))
            consumed_mask = sum(1 << v for v in consumed)
            self.assertEqual(_lower_diagonal(rows, width, consumed),
                             expected & consumed_mask)
            self.assertNotEqual(expected & consumed_mask, consumed_mask)
            for _ in range(8):
                values = tuple(rng.randrange(8) for _ in range(width))
                following = original_pass(rows, values)
                for variable, reader in enumerate(coefficients):
                    self.assertLessEqual(sum(c*x for c, x in zip(reader, values)), following[variable])

    def test_conditions_banks_and_reinjection_before_or_after_stop_source(self):
        immediate = (((0, 1), (), (2,)), ((2,), (), (3,)), ((3,), (), (0,)))
        delayed = (immediate[0], immediate[2], immediate[1])
        conditional_return = (immediate[0], ((2,), (4,), (3,)), immediate[2])
        conditional_delta = (((0, 1), (4,), (2,)), *immediate[1:])
        self.assertTrue(_lower_diagonal(immediate, 5) & 1)
        self.assertFalse(_lower_diagonal(delayed, 5) & 1)
        self.assertFalse(_lower_diagonal(conditional_return, 5) & 1)
        self.assertTrue(_lower_diagonal(conditional_delta, 5) & 1)
        reversed_banks = (((1, 0), (), (2,)), ((2,), (), (0,)))
        self.assertTrue(_lower_diagonal(reversed_banks, 3) & 1)
        self.assertFalse(_lower_diagonal(reversed_banks, 3) & 2)
        for rows in (immediate, delayed, conditional_return, conditional_delta):
            proof = _lower_diagonal(rows, 5)
            for values in itertools.product((0, 1, 2), repeat=5):
                following = original_pass(rows, values)
                for variable in range(5):
                    if proof >> variable & 1:
                        self.assertGreaterEqual(following[variable], values[variable])
        top = (((62, 63), (), (0,)), ((0,), (), (63,)))
        self.assertTrue(_lower_diagonal(top, 64) >> 63 & 1)

    def test_huge_query_memoizes_all_readers_and_wire_remains_identical(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        plan = GenericPlan(rows, 3)
        plan.certificate()
        before = tree_pack(plan.export())
        size_before = plan.describe()['program_bytes']
        with patch('l0_generic._lower_diagonal', wraps=_lower_diagonal) as calculate:
            result = plan.first_zero_global((1, 1 << 1024, 0), 0)
            self.assertEqual((result.status, result.steps), ('NEVER', 0))
            self.assertEqual(calculate.call_count, 1)
            self.assertTrue(plan._classified & 2)
            self.assertGreaterEqual(plan.describe()['program_bytes'], size_before)
            self.assertLessEqual(plan.describe()['program_bytes']-size_before, getsizeof(plan._classified))
            with patch('l0_generic._lower_diagonal', side_effect=AssertionError('hot recertification')):
                self.assertEqual(plan.first_zero_global((7, (1 << 1024)+9, 0), 0).status, 'NEVER')
        self.assertEqual(tree_pack(plan.export()), before)
        loaded = GenericPlan(rows, 3).load(tree_unpack(before))
        with patch('l0_generic._lower_diagonal', side_effect=AssertionError('LOAD recertification')):
            self.assertEqual(loaded.first_zero_global((2, 1 << 1024, 0), 0).status, 'NEVER')
        self.assertEqual(tree_pack(loaded.export()), before)

    def test_failed_1024_row_reader_is_not_recomputed_for_other_entries_or_after_load(self):
        rows = (((0, 1), (), ()),)+(((2,), (3,), (4,)),)*1023
        plan = GenericPlan(rows, 5)
        with patch('l0_generic._lower_diagonal', wraps=_lower_diagonal) as calculate:
            self.assertEqual(plan.first_zero_global((1 << 1024, 1, 0, 0, 0), 0).status, 'NEVER')
            self.assertEqual(calculate.call_count, 1)
            self.assertEqual(plan._classified, 3)  # No stored observer bits in a failed proof.
        loaded = GenericPlan(rows, 5).load(plan.export())
        with patch('l0_generic._lower_diagonal', side_effect=AssertionError('O(m) failed proof repeated')):
            for target in (plan, loaded):
                for offset in (1, 3, 17):
                    self.assertEqual(target.first_zero_global(((1 << 1024)+offset, 1, 0, 0, 0), 0).status, 'NEVER')

    @static_routes
    def test_cached_positive_reader_handles_small_new_masks_without_probe_or_fuel(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        for program, width, initial in ((rows, 3, (1, 1 << 1024, 0)),
                                        (CORE, 4, (1 << 1024, 1 << 1024, 1, 0))):
            plan = GenericPlan(program, width)
            self.assertEqual(plan.first_zero_global(initial, 0).status, 'NEVER')
            expected_marker = int(plan.certificate().kind == 'CORE_BOUNDED')
            with patch('l0_generic.one_pass', side_effect=AssertionError('cached lower probe')), \
                    patch('l0_generic.sum', side_effect=AssertionError('cached lower fuel'), create=True), \
                    patch('l0_generic._lower_diagonal', side_effect=AssertionError('cached lower proof')), \
                    patch.object(GenericPlan, 'run_bounded', side_effect=AssertionError('cached lower iteration')):
                for values in itertools.product((0, 2, 7), repeat=width-1):
                    result = plan.first_zero_global((5,)+values, 0)
                    self.assertEqual((result.status, result.steps), ('NEVER', expected_marker))
                    self.assertEqual(result.stats.get('literal_passes'), 0)
                initial_zero = (0,)+initial[1:]
                self.assertEqual(plan.first_zero_global(initial_zero, 0).status, 'FOUND')
            # Isolate the lower-reader gate from the independent proofs.
            from l0_bounds import Certificate
            plan._certificate = Certificate('TOTAL_FLOW', (1,)*width, 'rate')
            with patch.object(GenericPlan, 'prepare_linear', return_value=False), \
                    patch.object(GenericPlan, 'prepare_phase', return_value=False), \
                    patch.object(GenericPlan, 'prepare_extended', return_value=False), \
                    patch.object(GenericPlan, 'prepare_next', return_value=False), \
                    patch.object(GenericPlan, 'prepare_composed_face', return_value=False), \
                    patch.object(GenericPlan, 'prepare_history_four', return_value=False):
                self.assertIsNone(plan.first_zero_global(initial, 0))

    def test_small_scoped_unknown_and_unclassified_loads_do_not_build_readers(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        with patch('l0_generic._lower_diagonal', side_effect=AssertionError('unneeded readers')):
            plan = GenericPlan(rows, 3)
            self.assertEqual(plan.first_zero_global((1, 7, 0), 0).status, 'NEVER')
            self.assertIs(plan._classified, True)
            for pending in (RATE, SCOPED_FLAT):
                scoped = GenericPlan(pending, 1+max(v for row in pending for role in row for v in role))
                scoped.certificate()
                self.assertFalse(scoped.certificate().global_bound)
                GenericPlan(scoped.program, scoped.width).load(scoped.export())
            fresh = GenericPlan(rows, 3)
            self.assertFalse(GenericPlan(rows, 3).load(fresh.export())._classified)
        core = GenericPlan(CORE, 4)
        result = core.first_zero_global((1 << 1024, 1 << 1024, 0, 7), 0)
        self.assertEqual((result.status, result.steps), ('NEVER', 1))
        self.assertIs(core._classified, True)  # Exact fixed core precedes lower cooking.

    def test_pool_sqlite_derives_reader_once_from_checked_word_and_preserves_wire(self):
        from d0 import Pool
        from pid import Limits, encode
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        limits = Limits(max_depth=0)
        number, names = encode(rows, limits=limits)
        pool = Pool()
        analysis = pool.analyze(number, limits)
        word = analysis.parts[0].word
        plan = word.generic()
        values = [0]*analysis.width
        values[names[0]], values[names[1]] = 1, 1 << 1024
        local = tuple(values[v] for v in analysis.parts[0].local_to_global)
        variable = analysis.parts[0].local_to_global.index(names[0])
        plan.certificate()  # The first snapshot predates optional reader cooking.
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as directory:
            for queried in (False, True):
                path = Path(directory)/('readers_'+str(queried)+'.sqlite3')
                if queried:
                    self.assertEqual(plan.first_zero_global(local, variable).status, 'NEVER')
                wire = tree_pack(plan.export())
                pool.save(path)
                with patch('l0_generic._lower_diagonal', wraps=_lower_diagonal) as derive:
                    restored = Pool(path)
                    self.assertEqual(derive.call_count, 1)
                target = restored.analyze(number, limits).parts[0].word.generic()
                self.assertEqual(tree_pack(target.export()), wire)
                with patch('l0_generic._lower_diagonal', side_effect=AssertionError('hot SQL reader recook')):
                    self.assertEqual(target.first_zero_global(local, variable).status, 'NEVER')
                    restored.save(path)  # Merge-save also restores checked knowledge.
                merged = Pool(path).analyze(number, limits).parts[0].word.generic()
                # Merge-save may canonicalize an empty legacy Calendar codec.
                # The numeric/domain/Flat payloads and reader answer stay exact.
                after, before = merged.export(), tree_unpack(wire)
                self.assertEqual(after[:3], before[:3])
                self.assertEqual(after[4], before[4])
                self.assertEqual(merged.first_zero_global(local, variable).status, 'NEVER')


if __name__ == '__main__':
    unittest.main()
