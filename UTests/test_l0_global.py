"""Global first-zero decisions require an input-independent finite quotient."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from random import Random
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from d0_binary import tree_pack, tree_unpack
from l0_bounds import Certificate, check
from l0_generic import GenericPlan, Zero
from l0_words import Limits
from test_l0_generic import random_rows, static_routes


RATE = (((0, 1), (), (2,)), ((2,), (), (0,)),
        ((1,), (), (3, 4)), ((3,), (), (1,)), ((4,), (), (1,)))
CORE = (((0, 1), (), (2, 3)), ((2,), (), (0, 1)))
TOTAL = (((0, 1), (), (2,)),)
SCOPED_FLAT = (((0,), (), (1, 2)), ((1, 2), (), (0, 3)), ((2, 3), (), ()))


def literal_global(rows, values, variable, kind, maximum=10000):
    consumed = tuple(sorted({v for sources, _, _ in rows for v in sources}))
    x, events, steps, seen = list(values), 0, 0, set()
    while True:
        if not x[variable]:
            return steps
        mask = sum(1 << i for i, value in enumerate(x) if value)
        # An unchanged event counter and repeated mask imply a purely D0
        # cycle. For bounded core, outside magnitudes are never sources.
        key = ((tuple(x[v] for v in consumed), mask) if kind == 'CORE_BOUNDED'
               else (events, mask))
        if key in seen:
            return None
        if steps >= maximum:
            raise AssertionError('independent oracle budget exhausted')
        seen.add(key)
        for sources, guards, targets in rows:
            if all(x[g] > 0 for g in guards):
                amount = min(x[v] for v in sources)
                if amount and len(sources) == 2:
                    events += 1
                for source in sources:
                    x[source] -= amount
                for target in targets:
                    x[target] += amount
        steps += 1


class GlobalFirstZeroTests(unittest.TestCase):
    def test_initial_zero_and_nonconsumed_positive_do_not_cook(self):
        plan = GenericPlan(RATE, 6)
        with patch.object(GenericPlan, 'certificate', side_effect=AssertionError('unnecessary classification')):
            self.assertEqual(plan.first_zero_global((0, 3, 0, 0, 0, 7), 0).steps, 0)
            result = plan.first_zero_global((1, 3, 0, 0, 0, 7), 5)
            self.assertEqual((result.status, result.steps), ('NEVER', 0))
        self.assertFalse(plan._classified)
        self.assertIsNone(plan._store)

    def test_input_validation_is_retained_even_if_no_global_certificate_exists(self):
        plan = GenericPlan(RATE, 5)
        for values, variable in (((0,)*4, 0), ((0,)*5, 5), ((0,)*5, -1),
                                 ((0,)*5, True), ((0,)*5, None), ((True, 0, 0, 0, 0), 0),
                                 ((-1, 0, 0, 0, 0), 0)):
            with self.subTest(values=values, variable=variable), self.assertRaises(ValueError):
                plan.first_zero_global(values, variable)

    @static_routes
    def test_scoped_or_missing_certificates_are_not_promoted(self):
        plan = GenericPlan(RATE, 5)
        self.assertEqual(plan.certificate().method, 'rate')
        with patch.object(GenericPlan, '_new_global_static', return_value=None), \
                patch.object(GenericPlan, 'run_bounded', side_effect=AssertionError('scoped global search')):
            for cert in (plan.certificate(), None, Certificate('TOTAL_FLOW', ((0,)*5, (1,)*5), 'ladder')):
                plan._certificate, plan._classified = cert, True
                self.assertIsNone(plan.first_zero_global((1, 3, 0, 0, 0), 0))

    @static_routes
    def test_scoped_rate_and_global_linear_proof_are_independent(self):
        plan = GenericPlan(SCOPED_FLAT, 4)
        self.assertEqual(plan.certificate().method, 'rate')
        self.assertFalse(plan.certificate().global_bound)
        self.assertTrue(plan.prepare_flat())
        values = (1, 1, 1, 1)
        result = plan.first_zero_global(values, 0)
        self.assertEqual((result.status, result.certificate), ('NEVER', 'closed-linear'))
        plan.run_bounded((1, 1, 1, 1), 129, 0)
        self.assertFalse(plan.certificate().global_bound)

    def test_total_flow_bound_counts_full_pass_events_and_external_flags(self):
        plan = GenericPlan(TOTAL, 3)
        cert = plan.certificate()
        values = (7, 3, 0)
        fuel = sum(cert.weights[v]*values[v] for v in plan.consumed)
        bound = (fuel+2)*4
        with patch.object(GenericPlan, 'run_bounded', return_value=Zero('UP_TO', bound, None, {})) as bounded:
            result = plan.first_zero_global(values, 0)
        bounded.assert_called_once_with(values, bound, 0)
        self.assertEqual((result.status, result.steps, result.certificate), ('NEVER', bound, 'TOTAL_FLOW'))

    def test_core_bound_excludes_huge_constant_external_potential(self):
        rows = (((0, 1), (3,), (2,)), ((2,), (), (0, 1)))
        plan = GenericPlan(rows, 4)
        cert = Certificate('CORE_BOUNDED', (1, 1, 2, 9), 'integer')
        self.assertTrue(check(rows, cert.weights, cert.kind, cert.method))
        plan._certificate, plan._classified = cert, True
        values = (1, 1, 1, 1 << 20000)
        # Hc4; three consumed variables: min(C(7,3),5*5*3)=35.
        # The completed original probe uses one of those passes.
        with patch.object(GenericPlan, 'run_bounded', return_value=Zero('UP_TO', 34, None, {})) as bounded:
            result = plan.first_zero_global(values, 0)
        bounded.assert_called_once_with((2, 2, 0, 1 << 20000), 34, 0)
        self.assertEqual((result.status, result.steps), ('NEVER', 35))

    def test_core_probe_tracks_guard_only_flags_and_observes_original_boundaries(self):
        rows = (((0, 1), (3,), (2,)), ((2,), (), (0,)),
                ((4,), (), (5, 3)), ((5,), (), (4,)))
        plan = GenericPlan(rows, 6)
        cert = Certificate('CORE_BOUNDED', (1, 1, 1, 0, 1, 1), 'integer')
        self.assertTrue(check(rows, cert.weights, cert.kind, cert.method))
        plan._certificate, plan._classified = cert, True
        # The consumed values repeat after pass1, but guard3 changes0→positive.
        # Ignoring that flag would incorrectly claim NEVER1 for bank1.
        found = plan.first_zero_global((1, 1, 0, 0, 1, 0), 1)
        self.assertEqual((found.status, found.steps), ('FOUND', 2))
        found = plan.first_zero_global((1, 1, 0, 1, 1, 0), 1)
        self.assertEqual((found.status, found.steps), ('FOUND', 1))

    def test_fixed_core_probe_does_not_build_a_binomial_bound(self):
        plan = GenericPlan(CORE, 4)
        with patch('math.comb', side_effect=AssertionError('unneeded huge CORE state bound')):
            result = plan.first_zero_global((1 << 16384, 1 << 16384, 0, 0), 0)
        self.assertEqual((result.status, result.steps, result.stats['literal_passes']), ('NEVER', 1, 1))

    def test_global_dates_agree_with_independent_numeric_orbit(self):
        rng = Random(202610220629)
        counts = dict(D0=0, TOTAL_FLOW=0, CORE_BOUNDED=0)
        for _ in range(1200):
            width = rng.randrange(2, 7)
            rows = random_rows(rng, width)
            plan = GenericPlan(rows, width, limits=Limits(nodes=0, bytes=0))
            cert = plan.certificate()
            if cert is None or not cert.global_bound:
                continue
            counts[cert.kind] += 1
            values = tuple(rng.randrange(4) for _ in range(width))
            for variable in range(width):
                wanted = literal_global(rows, values, variable, cert.kind)
                result = plan.first_zero_global(values, variable)
                self.assertIsNotNone(result)
                self.assertEqual(result.status, 'NEVER' if wanted is None else 'FOUND')
                if wanted is not None:
                    self.assertEqual(result.steps, wanted)
        self.assertGreater(sum(counts.values()), 700)
        self.assertGreater(counts['CORE_BOUNDED'], 0)

    def test_open_or_warm_snapshots_need_no_new_fields_or_reclassification(self):
        for rows, values in ((TOTAL, (7, 3, 0)), (CORE, (1, 1, 0, 0))):
            for profile in (Limits(nodes=0, bytes=0), Limits()):
                plan = GenericPlan(rows, len(values), limits=profile)
                expected = [plan.first_zero_global(values, variable) for variable in range(len(values))]
                wire = tree_unpack(tree_pack(plan.export()))
                loaded = GenericPlan.restore(rows, len(values), wire)
                with patch('l0_bounds.classify', side_effect=AssertionError('global recooking after LOAD')):
                    actual = [loaded.first_zero_global(values, variable) for variable in range(len(values))]
                self.assertEqual([(r.status, r.steps) for r in actual],
                                 [(r.status, r.steps) for r in expected])
                self.assertEqual(loaded.export(), wire)

    def test_large_gmp_dates_and_closed_core_need_no_literal_fuel_enumeration(self):
        amount = (1 << 20000)+3
        refill = (((0, 1), (), (2,)), ((2,), (), (0,)))
        for profile in (Limits(nodes=0, bytes=0), Limits()):
            plan = GenericPlan(refill, 3, limits=profile)
            found = plan.first_zero_global((1, amount, 0), 1)
            self.assertEqual((found.status, found.steps), ('FOUND', amount))
            self.assertLess(found.stats.get('literal_passes', 0), 64)
            plan = GenericPlan(CORE, 4, limits=profile)
            closed = plan.first_zero_global((amount, amount, 0, 0), 0)
            self.assertEqual(closed.status, 'NEVER')
            self.assertLess(closed.stats.get('literal_passes', 0), 64)


class PublicGlobalFirstZeroTests(unittest.TestCase):
    @staticmethod
    def prepare(raw, values, limits=None, pool=None):
        from d0 import Pool
        from pid import encode
        number, labels = encode(raw, limits=limits)
        pool = pool or Pool()
        analysis = pool.analyze(number, limits)
        renamed = [0]*analysis.width
        for original, value in enumerate(values):
            if original in labels:
                renamed[labels[original]] = value
        return pool, analysis, number, labels, tuple(renamed)

    def test_component_routes_known_pending_rate_and_readonly(self):
        from components import Pending
        from pid import Limits as PIDLimits
        raw = RATE+(((10,), (20,), (11,)),)
        values = (1,)*21
        pool, analysis, _, names, renamed = self.prepare(raw, values, PIDLimits(max_depth=0))
        self.assertFalse(analysis.complete)
        self.assertTrue(analysis.available)
        self.assertEqual(analysis.first_zero_global(renamed, names[0]).status, 'NEVER')
        result = analysis.first_zero_global(renamed, names[10])
        self.assertEqual((result.status, result.steps), ('FOUND', 1))
        self.assertEqual(analysis.first_zero_global(renamed, names[11]).status, 'NEVER')
        self.assertEqual(analysis.first_zero_global(renamed, names[20]).status, 'NEVER')
        with self.assertRaises(Pending):
            analysis.first_zero(renamed, names[0])
        self.assertFalse(analysis.complete)
        self.assertEqual(tuple(analysis.apply(renamed, 0)), renamed)

    def test_single_root_call_proves_global_stop_at_its_boundary(self):
        from pid import Call
        raw = (Call(((0,), (4,), (1,)), (((2,), (), (3,)),)),)
        _, analysis, _, names, values = self.prepare(raw, (1,)*5)
        self.assertFalse(analysis.complete)
        self.assertTrue(analysis.available)
        bounded = analysis.first_zero_until(values, 2, names[0])
        self.assertEqual((bounded.status, bounded.steps), ('FOUND', 1))
        proof = analysis.first_zero_global(values, names[0])
        self.assertEqual((proof.status, proof.steps), ('FOUND', 1))
        self.assertEqual(analysis.first_zero_global(values, names[4]).status, 'NEVER')
        initial_zero = list(values)
        initial_zero[names[0]] = 0
        result = analysis.first_zero_global(initial_zero, names[0])
        self.assertEqual((result.status, result.steps), ('FOUND', 0))

    def test_public_validation_precedes_initial_zero_and_unavailable(self):
        from pid import Limits as PIDLimits
        _, analysis, _, names, values = self.prepare(RATE, (1,)*5, PIDLimits(max_depth=0))
        for data, variable in ((values[:-1], names[0]), (values, analysis.width), (values, -1),
                               (values, True), (values, None), ((True,)+values[1:], names[0]),
                               ((-1,)+values[1:], names[0])):
            with self.subTest(values=data, variable=variable), self.assertRaises((TypeError, ValueError)):
                analysis.first_zero_global(data, variable)

    def test_sqlite_shared_pool_global_cache_and_legacy_contract(self):
        from d0 import Pool
        from pid import Limits as PIDLimits
        root = Path(__file__).resolve().parents[1]/'build'
        with tempfile.TemporaryDirectory(dir=root, prefix='global-api-') as folder:
            path = Path(folder)/'knowledge.sqlite3'
            pool, analysis, number, names, values = self.prepare(CORE, (1, 1, 0, 0), PIDLimits(max_depth=0))
            before_complete = analysis.complete
            expected = [analysis.first_zero_global(values, variable) for variable in range(analysis.width)]
            pool.save(path)
            restored = Pool(path)
            copied = restored.analyze(number, PIDLimits(max_depth=0))
            with patch('l0_bounds.classify', side_effect=AssertionError('public global recooking after LOAD')):
                actual = [copied.first_zero_global(values, variable) for variable in range(copied.width)]
            self.assertEqual([(r.status, r.steps) for r in actual], [(r.status, r.steps) for r in expected])
            self.assertEqual(copied.complete, before_complete)
            restored.save(path)
            self.assertEqual(Pool(path).analyze(number, PIDLimits(max_depth=0)).complete, before_complete)

    def test_native_public_calls_rate_known_and_sqlite(self):
        from pid import Call, Limits as PIDLimits
        from test_d0_sqlite import Native
        cases = ((RATE+(((10,), (20,), (11,)),), (1,)*21, PIDLimits(max_depth=0)),
                 ((Call(((0,), (4,), (1,)), (((2,), (), (3,)),)),), (1,)*5, None),
                 (CORE, (1, 1, 0, 0), PIDLimits(max_depth=0)))
        root = Path(__file__).resolve().parents[1]/'build'
        with tempfile.TemporaryDirectory(dir=root, prefix='native-global-api-') as folder:
            for case, (rows, original, limits) in enumerate(cases):
                pool, analysis, number, names, values = self.prepare(rows, original, limits)
                expected = [analysis.first_zero_global(values, variable) for variable in range(analysis.width)]
                path = Path(folder)/('cache_'+str(case)+'.sqlite3')
                pool.save(path)
                with Native() as native:
                    native.request('load '+json.dumps(path.as_posix()))
                    suffix = ' 0 - - -' if limits else ''
                    description = native.request('analyze '+str(number)+suffix)
                    self.assertEqual(description['complete'], analysis.complete)
                    self.assertEqual(description['available'], analysis.available)
                    for variable, wanted in enumerate(expected):
                        command = 'firstzeroglobal '+str(description['id'])+' '+str(variable)+' '
                        command += str(len(values))+' '+' '.join(map(str, values))
                        actual = native.request(command)
                        self.assertEqual(actual['status'], 'UNAVAILABLE' if wanted is None else wanted.status)
                        if wanted is not None and wanted.status == 'FOUND':
                            self.assertEqual(actual['steps'], wanted.steps)
                    for invalid in ('0', str(len(values))+' '+' '.join(['-1']+list(map(str, values[1:])))):
                        response = native.request('firstzeroglobal '+str(description['id'])+' 0 '+invalid,
                                                  allow_error=True)
                        self.assertIn('error', response)


if __name__ == '__main__':
    unittest.main()
