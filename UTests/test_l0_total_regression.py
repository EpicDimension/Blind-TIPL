"""Independent finite-T L0 acceptance oracle and cross-engine regressions.

The literal oracle deliberately imports neither matrix nor generic-runtime
helpers.  Status UP_TO is a bounded answer, never a proof of nontermination.
The cases are also imported by benchmark_l0_total.py; importing this file does
not build a pool, compile a word or read a saved census.
"""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from dataclasses import dataclass
from importlib.util import find_spec
from itertools import product
from pathlib import Path
import json
import random
import subprocess
import unittest
from unittest.mock import patch
from test_l0_generic import static_routes
from test_l0_generic_wire import require_native_driver


@dataclass(frozen=True)
class Reference:
    values: tuple
    steps: int
    first_zero: object
    status: str


def literal(rows, values, horizon, stop=None):
    """Observe t=0 and complete original passes, not intermediate PCs."""
    state = list(values)
    if stop is not None and not state[stop]:
        return Reference(tuple(state), 0, 0, "FOUND")
    for step in range(horizon):
        for sources, guards, targets in rows:
            if any(state[g] == 0 for g in guards):
                continue
            amount = min(state[v] for v in sources)
            for source in sources:
                state[source] -= amount
            for target in targets:
                state[target] += amount
        if stop is not None and not state[stop]:
            return Reference(tuple(state), step+1, step+1, "FOUND")
    return Reference(tuple(state), horizon, None,
                     "NOT_REQUESTED" if stop is None else "UP_TO")


def width_of(rows):
    return 1+max(v for row in rows for role in row for v in role)


@dataclass(frozen=True)
class Case:
    name: str
    rows: tuple
    values: tuple
    horizon: int
    stop: object = None


def cases():
    """Boundary semantics, tied minima, control order and GMP promotion."""
    return (
        Case("clear_then_refill", (((0,), (), (1,)), ((1,), (), (0,))),
             (1, 0), 129, 0),
        Case("delta_then_refill", (((0, 1), (), (2,)), ((2,), (), (0, 1))),
             (1, 1, 0), 129, 0),
        Case("initial_zero", (((0, 1), (), (2,)),), (0, 2, 3), 257, 0),
        Case("zero_horizon", (((0, 1), (), (2,)),), (3, 2, 0), 0, 0),
        Case("one_pass_zero", (((0, 1), (), (2,)),), (3, 2, 0), 1, 1),
        Case("tied_minimum", (((0, 1), (), (2, 3)),), (7, 7, 2, 5), 1, 1),
        Case("guard_created_then_consumed", (
             ((0,), (), (2,)), ((1, 3), (2,), (4,)), ((2,), (), (0,))),
             (1, 7, 0, 11, 0), 17, 1),
        Case("guard_changes_later", (
             ((0, 1), (2,), (3,)), ((4,), (), (2,)), ((3,), (), (0,))),
             (11, 29, 0, 0, 1), 31, 1),
        Case("two_delta_interaction", (
             ((0, 1), (), (2,)), ((2, 3), (), (0,))),
             (11, 39, 5, 53), 71, 1),
        Case("ordinary_fibonacci_body", (
             ((0, 1), (), (2, 3)), ((2,), (), (0,)),
             ((4,), (), (0,)), ((3,), (), (4,))),
             (1, (1 << 257)+13, 0, 0, 0), 513, 1),
        Case("uint64_boundary", (((0,), (), (1, 2)), ((1,), (), (0,))),
             ((1 << 64)-1, 0, 1), 3),
        Case("uint64_promotes_at_late_target", (
             ((0, 1), (), (2, 3)), ((2,), (), (0,))),
             (7, (1 << 64)+3, 0, (1 << 64)-3), 17, 1),
        Case("large_input_small_answer", (((0, 1), (), (2,)),),
             ((1 << 4096)+1, (1 << 4096)+1, 0), 3, 0),
        Case("parameter_zero_blocks", (((0, 1), (2, 3), (4, 5)),),
             ((1 << 256)+1, 3, 0, 1, 9, 11), 129, 0),
        Case("independent_same_stop_time", (
             ((0, 1), (), (2,)), ((2,), (), (0,)),
             ((3,), (), (4, 5)), ((4,), (), (3,))),
             (1, 13, 0, 2, 0, 0), 29, 1),
    )


def random_cases(seed=202610212107, count=256):
    rng = random.Random(seed)
    for trial in range(count):
        n = rng.randrange(2, 11)
        rows = []
        for _ in range(rng.randrange(1, 13)):
            names = rng.sample(range(n), n)
            ns = rng.randrange(1, min(2, n)+1)
            ng = rng.randrange(min(2, n-ns)+1)
            nt = rng.randrange(min(2, n-ns-ng)+1)
            rows.append((tuple(sorted(names[:ns])),
                         tuple(sorted(names[ns:ns+ng])),
                         tuple(sorted(names[ns+ng:ns+ng+nt]))))
        bits = (3, 8, 64, 256)[trial % 4]
        values = tuple(rng.getrandbits(bits) if rng.randrange(3) else 0
                       for _ in range(n))
        yield Case("random_"+str(trial), tuple(rows), values,
                   (0, 1, 2, 7, 31, 129)[trial % 6],
                   None if trial % 3 == 0 else rng.randrange(n))


def normalize_status(status):
    status = getattr(status, "value", status)
    return str(status).rsplit(".", 1)[-1].upper()


def assert_result(test, result, reference, context):
    test.assertEqual(tuple(result.values), reference.values, context)
    test.assertEqual(result.steps, reference.steps, context)
    status = normalize_status(result.status)
    if reference.status == "FOUND":
        test.assertEqual(status, "FOUND", context)
        test.assertEqual(result.first_zero, reference.first_zero, context)
    elif reference.status == "UP_TO":
        test.assertIn(status, ("UP_TO", "NEVER"), context)
        if status == "UP_TO":
            test.assertIsNone(result.first_zero, context)
    else:
        test.assertIn(status, ("NOT_REQUESTED", "UP_TO", "COMPLETE"), context)


def generic_plan(rows, width, **kwargs):
    from l0_generic import GenericPlan
    return GenericPlan(rows, width, **kwargs)


def plan_counters(plan):
    counter = getattr(plan, "stats", None)
    if counter is not None:
        return dict(counter() if callable(counter) else counter)
    store = plan.store
    return dict(literal_passes=plan.literal_passes,
                jumped_passes=plan.jumped_passes, regions=len(store.leaves),
                proofs=store.proof_calls, hits=store.hits,
                declined=store.declined, nodes=len(store.nodes),
                cache_bytes=store.bytes)


class LiteralContractTests(unittest.TestCase):
    def test_stop_only_at_full_pass_boundaries(self):
        for case in cases()[:2]:
            result = literal(case.rows, case.values, case.horizon, case.stop)
            self.assertEqual(result.steps, case.horizon)
            self.assertIsNone(result.first_zero)

    def test_tie_clears_both_sources_and_adds_both_targets(self):
        case = next(c for c in cases() if c.name == "tied_minimum")
        self.assertEqual(literal(case.rows, case.values, 1, 1).values,
                         (0, 0, 9, 12))

    def test_d0_support_is_exact_for_all_small_input_masks(self):
        rows = (((0,), (2,), (1,)), ((1,), (), (0, 3)))
        for bits in product(range(2), repeat=4):
            a = literal(rows, bits, 7)
            b = literal(rows, tuple(19*v for v in bits), 7)
            self.assertEqual(tuple(bool(x) for x in a.values),
                             tuple(bool(x) for x in b.values))


@unittest.skipUnless(find_spec("l0_generic") is not None,
                     "l0_generic implementation is not installed")
class GenericContractTests(unittest.TestCase):
    def test_directed_and_random_full_state_and_stop(self):
        plans = {}
        for case in (*cases(), *random_cases()):
            key = case.rows, len(case.values)
            if key not in plans:
                plans[key] = generic_plan(*key)
            plan = plans[key]
            expected = literal(case.rows, case.values, case.horizon, case.stop)
            result = plan.run(case.values, case.horizon, case.stop)
            assert_result(self, result, expected, case.name)

    def test_bounded_zero_does_not_mean_never(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        plan = generic_plan(rows, 3)
        result = plan.run_bounded((1, 9, 0), 4, 1)
        self.assertEqual(normalize_status(result.status), "UP_TO")
        self.assertEqual(result.steps, 4)
        result = plan.run_bounded((1, 9, 0), 9, 1)
        self.assertEqual(normalize_status(result.status), "FOUND")
        self.assertEqual(result.steps, 9)

    def test_short_date_checks_all_consumed_coordinates_on_witness_match(self):
        rows = (((0,), (3,), ()), ((1, 2), (), (3,)), ((3,), (), (2,)))
        plan = generic_plan(rows, 4)
        # Coordinate 0 never moves at a pass boundary. Coordinate 1 still
        # exhausts on pass five, so agreement on the witness is insufficient.
        for horizon, status, elapsed in ((4, 'UP_TO', 4), (12, 'FOUND', 5)):
            result = plan.run((1, 9, 2, 0), horizon, 1, _termination_only=True)
            self.assertEqual((result.status, result.steps), (status, elapsed))
        rows = (((0,), (), (2,)), ((1,), (), (0,)), ((2,), (), (1,)))
        plan = generic_plan(rows, 3)
        result = plan.run((4, 7, 0), 12, 0, _termination_only=True)
        self.assertEqual((result.status, result.stats['literal_passes']), ('NEVER', 3))

    def test_zero_horizon_does_not_compile_faces(self):
        case = next(c for c in cases() if c.name == "zero_horizon")
        plan = generic_plan(case.rows, len(case.values))
        before = plan_counters(plan)
        result = plan.run(case.values, 0, case.stop)
        assert_result(self, result, literal(case.rows, case.values, 0, case.stop), case.name)
        after = plan_counters(plan)
        for name in ("regions", "proofs", "literal_passes", "jumped_passes"):
            self.assertEqual(after.get(name, 0), before.get(name, 0), name)

    def test_same_mask_different_minimum_order(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        plan = generic_plan(rows, 3)
        for values in ((1, 37, 0), (37, 1, 0), (17, 17, 0), (2, 37, 0)):
            for stop in (None, 0, 1, 2):
                expected = literal(rows, values, 43, stop)
                assert_result(self, plan.run(values, 43, stop), expected,
                              (values, stop))

    def test_wide_indices_do_not_truncate(self):
        rows = (((0, 258), (), (259,)), ((259,), (), (0,)))
        values = [0]*260
        values[0], values[258] = 3, 19
        plan = generic_plan(rows, 260)
        expected = literal(rows, values, 17, 258)
        assert_result(self, plan.run(tuple(values), 17, 258), expected, "wide")

    def test_very_wide_unused_columns_use_exact_sparse_fallback(self):
        rows = (((65536,), (), (0,)),)
        values = [0]*65537
        values[65536] = 7
        plan = generic_plan(rows, len(values))
        got = plan.run(tuple(values), 129, 65536)
        self.assertEqual((got.steps, got.first_zero, got.status), (1, 1, 'FOUND'))
        self.assertEqual(got.values[0], 7)
        self.assertFalse(any(got.values[1:]))

    @static_routes
    def test_structural_clocks_are_not_recooked_for_scaled_inputs(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        plan = generic_plan(rows, 3)
        plan.run((1, 1234, 0), 256, 1)
        before = plan_counters(plan)
        for scale in range(1, 129):
            values = (scale, scale*1234, 0)
            expected = literal(rows, values, 256, 1)
            assert_result(self, plan.run(values, 256, 1), expected, scale)
        after = plan_counters(plan)
        self.assertEqual(after["proofs"], before["proofs"])
        self.assertEqual(after["regions"], before["regions"])

    @static_routes
    def test_zero_cache_budget_keeps_exact_fallback(self):
        from l0_words import Limits
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        plan = generic_plan(rows, 3, limits=Limits(nodes=0, bytes=0, cells=0))
        for values in ((1, 329, 0), (329, 1, 0), (17, 17, 0)):
            expected = literal(rows, values, 257, 1)
            assert_result(self, plan.run(values, 257, 1), expected, values)
        self.assertEqual(len(plan.store.nodes), 0)
        self.assertEqual(len(plan.store.leaves), 0)
        self.assertEqual(len(plan.store.blocked), 1)


class IntegratedContractTests(unittest.TestCase):
    def setUp(self):
        from d0 import Pool
        from pid import Limits
        self.pool = Pool()
        self.limits = Limits(max_depth=0)

    def test_incomplete_remains_distinct_from_finite_T_availability(self):
        from components import Pending
        from pid import decode
        plan = self.pool.analyze(180619, limits=self.limits)
        self.assertFalse(plan.complete)
        self.assertTrue(plan.available)
        rows = decode(180619, limits=self.limits)
        for values in ((1,)*plan.width, tuple(range(1, plan.width+1))):
            for horizon in (0, 1, 2, 17, 129):
                self.assertEqual(tuple(plan.apply(values, horizon)),
                                 literal(rows, values, horizon).values)
                for stop in range(plan.width):
                    want = literal(rows, values, horizon, stop)
                    got = plan.evaluate(values, horizon, stop_variable=stop)
                    self.assertEqual((tuple(got.values), got.steps, got.terminated),
                                     (want.values, want.steps, want.status == "FOUND"))
            self.assertFalse(plan.complete)
        with self.assertRaises(Pending):
            plan.first_zero((1,)*plan.width, 0)
        with self.assertRaises(Pending):
            plan.mask_after((1 << plan.width)-1, 1)

    def test_short_pending_state_reuses_only_the_original_tape(self):
        from pid import decode

        pid = 180619
        plan = self.pool.analyze(pid, self.limits)
        rows = decode(pid, limits=self.limits)
        values = (1,)*(plan.width-1)+(1 << 96,)
        for horizon in (4, 7, 16, 32):
            self.assertEqual(plan.apply(values, horizon), literal(rows, values, horizon).values)
        self.assertEqual(self.pool.stats()['generic_plans'], 0)
        for horizon in (32, 257, 4, 16):
            for stop in range(plan.width):
                want = literal(rows, values, horizon, stop)
                got = plan.evaluate(values, horizon, stop_variable=stop)
                self.assertEqual((got.values, got.steps, got.terminated),
                                 (want.values, want.steps, want.first_zero is not None))
                if got.terminated:
                    self.assertEqual(got.first_zero, want.first_zero)

    def test_independent_components_use_one_termination_time(self):
        from pid import decode, encode
        base = decode(180619, limits=self.limits)
        n = width_of(base)
        raw = tuple(base)+(((n,), (), (n+1, n+2)), ((n+1,), (), (n,)))
        pid, labels = encode(raw, limits=self.limits)
        plan = self.pool.analyze(pid, limits=self.limits)
        self.assertFalse(plan.complete)
        values = tuple(2*i+1 for i in range(plan.width))
        rows = decode(pid, limits=self.limits)
        for horizon in (0, 1, 7, 129):
            for stop in range(plan.width):
                want = literal(rows, values, horizon, stop)
                got = plan.evaluate(values, horizon, stop_variable=stop)
                self.assertEqual((tuple(got.values), got.steps, got.terminated),
                                 (want.values, want.steps, want.status == "FOUND"),
                                 (horizon, stop))

    def test_legacy_known_first_zero_metadata_survives_zero_horizon(self):
        from pid import decode, encode
        base = decode(180619, limits=self.limits)
        n = width_of(base)
        raw = tuple(base)+(((n,), (), (n+1,)),)
        pid, labels = encode(raw, limits=self.limits)
        plan = self.pool.analyze(pid, limits=self.limits)
        values = (1,)*plan.width
        stop = labels[n]
        self.assertFalse(plan.complete)
        self.assertEqual(plan.first_zero(values, stop), 1)
        got = plan.evaluate(values, 0, stop_variable=stop)
        self.assertEqual((tuple(got.values), got.steps, got.first_zero, got.terminated),
                         (values, 0, 1, False))


class WholePoolContinuationTests(unittest.TestCase):
    def test_open_original_pc_branch_survives_sqlite_and_can_continue(self):
        from d0 import Pool
        from pid import Limits, encode
        import tempfile
        rows = (((0, 1), (2,), (3,)), ((3,), (), (0, 1)))
        limits = Limits(max_depth=0)
        pid, labels = encode(rows, limits=limits)
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as folder:
            path = Path(folder)/'open.sqlite3'
            pool = Pool()
            analysis = pool.analyze(pid, limits)
            self.assertEqual(len(analysis.parts), 1)
            part = analysis.parts[0]
            plan = part.word.generic()
            def local(original):
                global_values = [0]*analysis.width
                for variable, value in enumerate(original):
                    global_values[labels[variable]] = value
                return tuple(global_values[v] for v in part.local_to_global)
            blocked, left, right = map(local, ((7, 3, 0, 0), (7, 3, 1, 0), (3, 7, 1, 0)))
            first = plan.store.lookup(blocked)
            plan.store.clocks_for(first)
            before = plan.store.export()
            pool.save(path)
            restored = Pool(path)
            copy = restored.analyze(pid, limits).parts[0].word.generic()
            self.assertEqual(copy.store.export(), before)
            def forbidden(*args, **kwargs):
                raise AssertionError('a loaded known original-PC branch was recompiled')
            with patch('l0_words.compile_leaf', forbidden):
                loaded = copy.store.lookup(blocked)
                self.assertEqual(loaded.decisions, first.decisions)
            for values in (left, right):
                leaf = copy.store.lookup(values)
                self.assertIsNotNone(leaf)
                copy.store.clocks_for(leaf)
                self.assertEqual(copy.run(values, 129).values,
                                 literal(copy.program, values, 129).values)
            self.assertGreater(len(copy.store.leaves), 1)
            restored.save(path)
            again = Pool(path).analyze(pid, limits).parts[0].word.generic()
            def canonical(snapshot):
                version, width, profile, leaves, denied, proofs = snapshot
                return (version, width, profile, tuple(sorted(zip(leaves, proofs))), tuple(sorted(denied)))
            self.assertEqual(canonical(again.store.export()), canonical(copy.store.export()))


def native_request(case, mode=0):
    chunks = [str(len(case.values)), str(len(case.rows)), str(case.horizon),
              str(-1 if case.stop is None else case.stop), str(mode)]
    for row in case.rows:
        for role in row:
            chunks.append(str(len(role)))
            chunks.extend(map(str, role))
    chunks.extend(map(str, case.values))
    return ' '.join(chunks)+'\n'


class NativeGenericTests(unittest.TestCase):
    def test_gmp_and_python_match_independent_oracle(self):
        executable = require_native_driver()
        queries = []
        expected = []
        for case in (*cases(), *random_cases(202610212258, 1000)):
            queries.append(native_request(case))
            expected.append((0, case, literal(case.rows, case.values, case.horizon, case.stop)))
            if case.stop is not None:
                queries.append(native_request(case, 1))
                expected.append((1, case, literal(case.rows, case.values, case.horizon, case.stop)))
        process = subprocess.run([executable, '--protocol'],
                                 input=''.join(queries), capture_output=True,
                                 text=True, check=True, timeout=120)
        lines = process.stdout.splitlines()
        self.assertEqual(len(lines), len(expected))
        for line, (mode, case, reference) in zip(lines, expected):
            fields = tuple(map(int, line.split()))
            status, step = fields[:2]
            if mode == 0:
                self.assertEqual(fields[2:], reference.values, case.name)
                self.assertEqual(step, reference.steps, case.name)
            if reference.status == 'FOUND':
                self.assertEqual((status, step), (0, reference.steps), case.name)
            else:
                self.assertIn(status, (1, 2), case.name)


if __name__ == "__main__":
    unittest.main()
