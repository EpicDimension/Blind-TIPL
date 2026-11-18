"""Public API regression checks for optimization-only changes.

The oracle executes the original instruction stream.  No timing thresholds are
part of these tests: performance measurements live in the separate benchmark.
"""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import json
from pathlib import Path
import shutil
import tempfile
import unittest

import d0_binary as binary
from components import Pending
from d0 import Pool
from pid import decode, encode
from test_d0_sqlite import Native, database
from test_finite_delta import L0, cases, literal, prepared, zero_times
from test_nonrenewable import rotation


HERE = Path(__file__).resolve().parents[1]
REACHED_TAILS = ((154142, 276658), (154160, 276680), (155324, 278456),
           (161918, 288274), (161936, 288296), (166988, 295880),
           (169694, 299890), (169712, 299912), (177470, 311506), (177488, 311528))
PENDING = ((180619, 327851), (184507, 333659), (188395, 339467),
           (191936, 344764), (192283, 345275), (193040, 334760),
           (196171, 351083), (200059, 356891), (201685, 363189), (201793, 363321))
PREVIOUS_PENDING = ((1771, 2603), (1879, 2735), (2402, 3550), (2420, 3572),
           (2421, 3573), (2425, 3577), (2510, 3682), (2528, 3704),
           (2529, 3705), (2533, 3709))
STABLE = ("matrices", "supports", "nodes", "successor_computations",
          "matrix_products", "compiles", "word_compiles", "words", "recipes",
          "analyses", "finite_delta_plans", "finite_delta_projections",
          "finite_delta_operators", "finite_delta_endpoints")


def inputs(values):
    """Different quantities with exactly the same positivity mask."""
    return (tuple(values), tuple((1 << 129)+17*i+1 if v else 0
                                for i, v in enumerate(values)))


def query_cases():
    chosen = {"once_empty", "once_live", "guard_enabled", "two_sources",
              "shared_producer", "mixed_DAG", "CRT3_5", "NEVER", "delta_late"}
    for name, raw, original in cases():
        if name in chosen:
            plan, program, values, labels = prepared(raw, original)
            yield name, plan.pid, program, values
    # Several deltas consume a common source and a common ordinary producer.
    raw = (((0, 1), (), (3,)), ((0, 2), (), (4,)), ((5,), (), (0,)),
           ((6,), (), (1, 2)))
    plan, program, values, _ = prepared(raw, {0: 2, 1: 5, 2: 7, 3: 0,
                                            4: 0, 5: 3, 6: 11})
    yield "shared_delta_sources", plan.pid, program, values


def retained(pool):
    stats = pool.stats()
    return {key: stats[key] for key in STABLE if key in stats}


def answers(pool, items):
    result = []
    for _, pid, program, original in items:
        plan = pool.analyze(pid, L0)
        result.append(tuple((tuple(plan.apply(values, t) for t in (0, 1, 2, 7, 14, 15, 16)),
                             tuple(plan.first_zero(values, v) for v in range(plan.width)))
                            for values in inputs(original)))
    return tuple(result)


def native_answers(native, items):
    result = []
    for _, pid, _, original in items:
        meta = native.request(f"analyze {pid} 0 - - -")
        current = []
        for values in inputs(original):
            vector = f"{len(values)} "+" ".join(map(str, values))
            out = tuple(tuple(native.request(f"applyl0 {meta['id']} {t} {vector}")["values"])
                        for t in (0, 1, 2, 7, 14, 15, 16))
            zeros = tuple(native.request(f"firstzeroknown {meta['id']} {v} {vector}")["step"]
                          for v in range(len(values)))
            current.append((out, zeros))
        result.append(tuple(current))
    return tuple(result)


class RuntimeOptimizationTests(unittest.TestCase):
    def test_literal_values_termination_and_horizon(self):
        for name, pid, program, original in query_cases():
            pool = Pool(); plan = pool.analyze(pid, L0)
            self.assertTrue(plan.complete, name)
            for values in inputs(original):
                first = zero_times(program, values)
                horizons = {0, 1, 2, 7, 14, 15, 16}
                horizons.update(t+d for t in first if t is not None for d in (-1, 0, 1)
                                if t+d >= 0)
                for t in sorted(horizons):
                    self.assertEqual(plan.apply(values, t), literal(program, values, t), (name, t))
                    for variable, zero in enumerate(first):
                        actual = t if zero is None else min(t, zero)
                        result = plan.evaluate(values, t, stop_variable=variable)
                        self.assertEqual((result.values, result.steps, result.first_zero,
                                          result.terminated),
                                         (literal(program, values, actual), actual, zero,
                                          zero is not None and zero <= t),
                                         (name, t, variable))
                self.assertEqual(tuple(plan.first_zero(values, v) for v in range(plan.width)), first)

    def test_expanded_frontier_keeps_numeration_and_distinguishes_finite_fallback(self):
        pool = Pool()
        for pid, canonical in PREVIOUS_PENDING+REACHED_TAILS:
            self.assertEqual(encode(decode(pid, limits=L0))[0], canonical)
            self.assertTrue(pool.analyze(pid, L0).complete)
        # The exhaustive standalone census determines this ordered frontier;
        # this test checks production preflight without retaining 177k Pools.
        for pid, canonical in PENDING:
            plan = pool.analyze(pid, L0)
            self.assertEqual(encode(decode(pid, limits=L0))[0], canonical)
            self.assertFalse(plan.complete)
            values = (1,)*plan.width
            self.assertTrue(plan.available)
            self.assertEqual(plan.apply(values, 1), literal(decode(pid, limits=L0), values, 1))

    def test_repeated_queries_do_not_recook(self):
        items, pool = tuple(query_cases()), Pool()
        expected = answers(pool, items)
        before = retained(pool)
        for _ in range(3):
            self.assertEqual(answers(pool, items), expected)
        self.assertEqual(retained(pool), before)

    def test_finite_delta_partial_D0_prefix_at_transient_boundaries(self):
        for n in (16, 64):
            positions = tuple(range(n+3, n+70)); scratch = n+70
            chain = tuple(((v,), (), (0 if v == 3 else v-1,)) for v in range(3, n+3))
            raw = (((0, 1), (positions[0],), (2,)),)+chain+rotation(positions, scratch)
            initial = {0: 2, 1: 1 << 200, 2: 0, scratch: 0}
            initial.update({v: v+1 for v in range(3, n+3)})
            initial.update({v: int(i == 1) for i, v in enumerate(positions)})
            plan, program, values, _ = prepared(raw, initial)
            for vector in inputs(values):
                for t in (0, 1, n-2, n-1, n, n+1):
                    self.assertEqual(plan.apply(vector, t), literal(program, vector, t), (n, t))

    def test_python_sqlite_retains_learned_queries(self):
        build = HERE/"build"; build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=build, prefix="optimization sqlite ") as folder:
            path = Path(folder)/"state.sqlite3"
            items, pool = tuple(query_cases()), Pool()
            expected = answers(pool, items); pool.save(path)
            restored = Pool().load(path)
            before = retained(restored)
            self.assertEqual(answers(restored, items), expected)
            self.assertEqual(retained(restored), before)

    def test_native_and_both_sqlite_directions(self):
        build = HERE/"build"; build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=build, prefix="optimization native ") as folder:
            path, reverse = Path(folder)/"python.sqlite3", Path(folder)/"native.sqlite3"
            items, pool = tuple(query_cases()), Pool()
            expected = answers(pool, items); pool.save(path)
            with Native() as native:
                native.request("load "+json.dumps(path.as_posix()))
                before = {k: v for k, v in native.request("stats").items() if k in STABLE}
                self.assertEqual(native_answers(native, items), expected)
                self.assertEqual({k: v for k, v in native.request("stats").items() if k in STABLE}, before)
                native.request("save "+json.dumps(reverse.as_posix()))
            restored = Pool().load(reverse)
            before = retained(restored)
            self.assertEqual(answers(restored, items), expected)
            self.assertEqual(retained(restored), before)

    def test_scatter_native_resume_and_legacy_cache_without_descriptor(self):
        n = 64
        matrix = tuple(tuple(int(i == j+1) for j in range(n)) for i in range(n))
        values = tuple((1 << 129)+i for i in range(n))
        pool = Pool(); engine = pool.from_matrix(matrix)
        horizons = (2, 7, 31, 62, 63)
        expected = tuple(engine.apply(values, t) for t in horizons)
        build = HERE/"build"; build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=build, prefix="scatter exchange ") as folder:
            path, reverse, legacy = (Path(folder)/name for name in
                                     ("python.sqlite3", "native.sqlite3", "legacy.sqlite3"))
            pool.save(path)
            with database(path) as connection:
                scatter = connection.execute("SELECT key,value FROM d0_entries WHERE slot=99").fetchone()
                self.assertIsNotNone(scatter)
                self.assertEqual(connection.execute("SELECT count(*) FROM d0_entries WHERE slot=5").fetchone()[0], 0)
            with Native() as native:
                native.request("load "+json.dumps(path.as_posix()))
                handle = native.matrix(matrix)
                before = {k: v for k, v in native.request("stats").items() if k in STABLE}
                self.assertEqual(tuple(native.apply(handle, values, t) for t in horizons), expected)
                for t in (n, 1 << 96):
                    self.assertEqual(native.apply(handle, values, t), (0,)*n)
                self.assertEqual({k: v for k, v in native.request("stats").items() if k in STABLE}, before)
                native.request("save "+json.dumps(reverse.as_posix()))
                mask = (1 << n)-1
                route = native.request(f"trajectory {handle} {mask}")
                self.assertEqual(route["states"], [mask ^ ((1 << t)-1) for t in range(n+1)])
                populated = native.request("stats")
                self.assertEqual(populated["successor_computations"]-before["successor_computations"], n+1)
                self.assertEqual(native.request(f"firstzero {handle} {mask} {n-1}")["step"], n)
                self.assertEqual(native.request("stats")["successor_computations"], populated["successor_computations"])
            with database(reverse) as connection:
                self.assertEqual(connection.execute("SELECT key,value FROM d0_entries WHERE slot=99").fetchone(), scatter)
                self.assertEqual(connection.execute("SELECT count(*) FROM d0_entries WHERE slot=5").fetchone()[0], 0)
            restored = Pool().load(reverse)
            engine = restored.from_matrix(matrix); before = retained(restored)
            self.assertEqual(tuple(engine.apply(values, t) for t in horizons), expected)
            self.assertEqual(retained(restored), before)
            shutil.copyfile(reverse, legacy)
            with database(legacy) as connection:
                connection.execute("DELETE FROM d0_entries WHERE slot=99")
            legacy_engine = Pool().load(legacy).from_matrix(matrix)
            self.assertEqual(tuple(legacy_engine.apply(values, t) for t in horizons), expected)
            with Native() as native:
                native.request("load "+json.dumps(legacy.as_posix()))
                handle = native.matrix(matrix)
                self.assertEqual(tuple(native.apply(handle, values, t) for t in horizons), expected)

    def test_native_rejects_corrupt_scatter_descriptor_atomically(self):
        n = 16
        matrix = tuple(tuple(int(i == j+1) for j in range(n)) for i in range(n))
        pool = Pool(); pool.from_matrix(matrix).apply(tuple(range(n)), n-2)
        build = HERE/"build"; build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=build, prefix="scatter corrupt ") as folder:
            source = Path(folder)/"good.sqlite3"; pool.save(source)
            for mode in ("version", "destination", "square", "power", "key"):
                bad = Path(folder)/(mode+".sqlite3"); shutil.copyfile(source, bad)
                with database(bad) as connection:
                    owner, key, data = connection.execute("SELECT owner,key,value FROM d0_entries WHERE slot=99 LIMIT 1").fetchone()
                    version, destination, squares, powers = binary.tree_unpack(bytes(data))
                    if mode == "version":
                        version = 2
                    elif mode == "destination":
                        destination = (n,)+destination[1:]
                    elif mode == "square":
                        squares = (tuple(-1 for _ in range(n)),)+squares[1:]
                    elif mode == "power":
                        powers = ((powers[0][0], tuple(-1 for _ in range(n))),)+powers[1:]
                    else:
                        connection.execute("UPDATE d0_entries SET key=? WHERE owner=? AND slot=99", (b"bad", owner))
                    if mode != "key":
                        connection.execute("UPDATE d0_entries SET value=? WHERE owner=? AND slot=99 AND key=?",
                                           (binary.tree_pack((version, destination, squares, powers)), owner, key))
                with self.subTest(mode=mode), Native() as native:
                    before = native.request("stats")
                    self.assertIn("error", native.request("load "+json.dumps(bad.as_posix()), allow_error=True))
                    self.assertEqual(native.request("stats"), before)
                    native.request("load "+json.dumps(source.as_posix()))


if __name__ == "__main__":
    unittest.main()
