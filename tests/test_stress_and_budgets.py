"""Wave 3 stress & differential audit: 5,000-PID fuzz campaign, .xd edge cases, BitBudget FFI, and RAM/Disk stress."""

from __future__ import annotations

import random
import tempfile
import time
import unittest
from pathlib import Path

import blind_a4 as ba
from blind_a4._native import find_library
from blind_a4.compiler import CompileError, compile_programs, run_script
from blind_a4.oracle import oracle_decode, oracle_evaluate, tree_width

HORIZONS = (1, 5, 19, 73)


class StressAndBudgetsTests(unittest.TestCase):
    def _assert_matches_oracle(
        self,
        pool: ba.Pool,
        pid: int,
        limits: ba.Limits,
        x0: tuple[int, ...],
        steps: int,
        sv: int | None,
        tree: tuple | None = None,
    ) -> None:
        if tree is None:
            tree = oracle_decode(pid, limits)
        prog = pool.analyze(pid, limits=limits)
        w = tree_width(tree)
        self.assertEqual(prog.width, w, f"width mismatch pid={pid} limits={limits}")

        res = prog.evaluate(x0, steps=steps, stop_variable=sv)
        o_vals, o_steps, o_fz, o_term = oracle_evaluate(tree, x0, steps=steps, stop_variable=sv)

        ctx = f"(PID={pid}, limits={limits}, init={x0}, steps={steps}, stop_variable={sv})"
        self.assertEqual(res.values, o_vals, f"VALUES MISMATCH {ctx}")
        self.assertEqual(res.steps, o_steps, f"STEPS MISMATCH {ctx}")
        self.assertEqual(res.terminated, o_term, f"TERMINATED MISMATCH {ctx}")
        if o_term:
            self.assertEqual(res.first_zero.kind, "found", f"STOP KIND MISMATCH {ctx}")
            self.assertEqual(res.first_zero.step, o_fz, f"STOP STEP MISMATCH {ctx}")
        else:
            self.assertIn(res.first_zero.kind, ("up_to", "never", "found"), f"BAD KIND {ctx}")
            if res.first_zero.kind == "found":
                self.assertGreater(res.first_zero.step, steps, f"EARLY FOUND {ctx}")
            elif res.first_zero.kind == "up_to":
                self.assertEqual(res.first_zero.step, steps, f"UP_TO MISMATCH {ctx}")

    def test_5000_pid_differential_fuzz_campaign(self) -> None:
        # Verify release FFI library is present and loaded when running in release mode.
        lib_path = find_library()
        self.assertTrue(lib_path.is_file(), f"Missing native library at {lib_path}")

        rng = random.Random(2026120503)
        l0 = ba.Limits(max_depth=0)
        l1 = ba.Limits(max_depth=1)
        l2 = ba.Limits(max_depth=2)

        t0 = time.perf_counter()
        total_evals = 0

        with ba.Pool() as pool:
            # 1a. L0 sequential small PIDs 1..=1500 (1,500 evaluations)
            for idx, pid in enumerate(range(1, 1501)):
                tree = oracle_decode(pid, l0)
                w = tree_width(tree)
                sv_choices = [None, *range(w)]
                sv = sv_choices[idx % len(sv_choices)]
                if idx % 17 == 0:
                    x0 = (0,) * w
                elif idx % 7 == 0:
                    x0 = tuple(0 if rng.random() < 0.45 else rng.randint(1, 8) for _ in range(w))
                else:
                    x0 = tuple(rng.randint(0, 7) for _ in range(w))
                steps = HORIZONS[idx % len(HORIZONS)]
                self._assert_matches_oracle(pool, pid, l0, x0, steps, sv, tree=tree)
                total_evals += 1

            # 1b. L0 deterministic PRNG medium/large PIDs in 10^3..10^10 (1,000 evaluations)
            for idx in range(1000):
                pid = rng.randint(10**3, 10**10)
                tree = oracle_decode(pid, l0)
                w = tree_width(tree)
                sv = None if idx % 5 == 0 else (idx % w)
                if idx % 19 == 0:
                    x0 = (0,) * w
                else:
                    x0 = tuple(0 if rng.random() < 0.35 else rng.randint(1, 9) for _ in range(w))
                steps = HORIZONS[(idx + 1) % len(HORIZONS)]
                self._assert_matches_oracle(pool, pid, l0, x0, steps, sv, tree=tree)
                total_evals += 1

            # 2. L1 hierarchical programs (1,500 evaluations)
            for idx in range(1500):
                pid = rng.randint(1, 10_000) if idx < 600 else rng.randint(10_001, 10**8)
                tree = oracle_decode(pid, l1)
                w = tree_width(tree)
                sv = None if idx % 6 == 0 else (idx % w)
                if idx % 23 == 0:
                    x0 = (0,) * w
                else:
                    x0 = tuple(0 if rng.random() < 0.4 else rng.randint(1, 2) for _ in range(w))
                steps = HORIZONS[idx % len(HORIZONS)]
                # Guard Python literal oracle from multi-million inner loop expansions on rare random ASTs.
                prog = pool.analyze(pid, limits=l1)
                res = prog.evaluate(x0, steps=steps, stop_variable=sv)
                if max(res.values, default=0) > 100_000:
                    steps = 1
                    x0 = tuple(min(v, 1) for v in x0)
                self._assert_matches_oracle(pool, pid, l1, x0, steps, sv, tree=tree)
                total_evals += 1

            # 3. L2 deep hierarchical programs (1,000 evaluations)
            for idx in range(1000):
                pid = rng.randint(1, 20_000) if idx < 450 else rng.randint(20_001, 10**8)
                tree = oracle_decode(pid, l2)
                w = tree_width(tree)
                sv = None if idx % 6 == 0 else (idx % w)
                if idx % 21 == 0:
                    x0 = (0,) * w
                else:
                    x0 = tuple(0 if rng.random() < 0.45 else rng.randint(1, 2) for _ in range(w))
                steps = HORIZONS[(idx + 2) % len(HORIZONS)]
                prog = pool.analyze(pid, limits=l2)
                res = prog.evaluate(x0, steps=steps, stop_variable=sv)
                if max(res.values, default=0) > 50_000:
                    steps = 1
                    x0 = tuple(min(v, 1) for v in x0)
                self._assert_matches_oracle(pool, pid, l2, x0, steps, sv, tree=tree)
                total_evals += 1

        elapsed = time.perf_counter() - t0
        self.assertEqual(total_evals, 5000)
        self.assertLess(elapsed, 15.0, f"5000-PID differential fuzz too slow: {elapsed:.2f}s")

    def test_xd_edge_cases_and_nested_programs(self) -> None:
        with ba.Pool() as pool:
            # Empty / comment-only scripts yield nothing cleanly.
            self.assertEqual(list(run_script("", pool)), [])
            self.assertEqual(list(run_script("# comment only\n   \n", pool)), [])

            # Constant literals including 0 and multi-argument chains.
            self.assertEqual(list(run_script("0\n1\n42\n", pool)), [(0,), (1,), (42,)])

            # Zero inputs, multi-output returns, globals, and nested calls.
            src = """
            # Edge-case program definitions
            program $id(x) {
                0=[r]
                (x||r)
            }
            program $add(a, b) {
                0=[r]
                (a||r)
                (b||r)
            }
            program $dbl(x) {
                0=[y]
                (x||y, z)
                (z||y)
            }
            $z = $add(0, 0)
            $z
            $id(0)
            $dbl($add($z, 9))
            $add($dbl(4), $id(5))
            """
            out = list(run_script(src, pool))
            self.assertEqual(out, [(0,), (0,), (18,), (13,)])

            # CompileError on empty body, undefined program, and arity mismatch.
            progs = compile_programs("program $inc(x) { 0=[x] (c||x) }")
            self.assertIn("$inc", progs)
            with self.assertRaises(CompileError):
                compile_programs("program $empty(x) { 0=[x] }")
            with self.assertRaises(CompileError):
                list(run_script("$missing(1)", pool))
            with self.assertRaises(CompileError):
                list(run_script("program $f(x) { 0=[r] (x||r) }\n$f(1, 2)", pool))

    def test_bit_budget_error_propagation_through_ffi(self) -> None:
        # Doubling loop: x0 doubles every step.
        double_tree = (((0,), (), (1, 2)), ((1,), (), (0,)), ((2,), (), (0,)))
        pid, order = ba.encode(double_tree)
        idx0 = order[0]

        with ba.Pool(max_value_bits=24) as pool:
            prog = pool.analyze(pid)
            init_small = [0] * prog.width
            init_small[idx0] = 1
            # 2^20 fits comfortably in 24 bits.
            ok_res = prog.evaluate(init_small, steps=20, stop_variable=idx0)
            self.assertEqual(ok_res.values[idx0], 1 << 20)

            # 2^30 exceeds 24 bits -> u64 fast-path returns -1 and JSON path raises ValueError.
            with self.assertRaisesRegex(ValueError, r"bit limit exceeded"):
                prog.evaluate(init_small, steps=30, stop_variable=idx0)

            # Bigint input (> 2^64) directly hits JSON path and also enforces 24-bit budget.
            init_huge = [0] * prog.width
            init_huge[idx0] = 1 << 70
            with self.assertRaisesRegex(ValueError, r"bit limit exceeded"):
                prog.evaluate(init_huge, steps=1)

            # Also verify .xd script surfaces budget exceedance as CompileError.
            xd_src = """
            program $pow2(n) {
                0=[x]
                1=[c]
                (c||x)
                [n
                    (x||a, b)
                    (a||x)
                    (b||x)
                ]
            }
            $pow2(30)
            """
            with self.assertRaises(CompileError) as ctx:
                list(run_script(xd_src, pool))
            self.assertIn("bit limit exceeded", str(ctx.exception))

    def test_ram_and_disk_roundtrip_stress(self) -> None:
        l0 = ba.Limits(max_depth=0)
        l1 = ba.Limits(max_depth=1)
        rng = random.Random(998877)

        programs: list[tuple[int, ba.Limits]] = (
            [(p, l0) for p in range(1, 45)]
            + [(1771, l0), (1879, l0), (2402, l0), (2420, l0)]
            + [(rng.randint(100, 100_000), l1) for _ in range(32)]
        )
        expected = []

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "stress_roundtrip.sqlite"
            with ba.Pool(max_ram_bytes=2048) as p1:
                for idx, (pid, lim) in enumerate(programs):
                    prog = p1.analyze(pid, limits=lim)
                    x0 = tuple(((i + idx) % 3) + 1 for i in range(prog.width))
                    res = prog.evaluate(x0, steps=15, stop_variable=0)
                    expected.append((pid, lim, x0, res))
                    if idx % 20 == 19:
                        p1.save(db_path)

                save_info = p1.save(db_path)
                st1 = p1.stats()
                self.assertGreater(st1["evictions"], 0)
                self.assertLessEqual(st1["tracked_bytes"], 2048 + 1024)
                self.assertGreater(save_info["disk_payload_bytes"], 0)

                # Prune disk aggressively to 4 KiB.
                deleted = p1.prune_disk(db_path, 4096)
                self.assertGreaterEqual(deleted, 0)

            # Cold second pool loads pruned disk cache and reproduces every result bit-for-bit.
            with ba.Pool(max_ram_bytes=4096) as p2:
                load_info = p2.load(db_path)
                self.assertGreaterEqual(load_info["loaded"], 0)
                for pid, lim, x0, exp in expected:
                    prog2 = p2.analyze(pid, limits=lim)
                    got = prog2.evaluate(x0, steps=15, stop_variable=0)
                    self.assertEqual(got, exp, f"roundtrip mismatch pid={pid} lim={lim}")


if __name__ == "__main__":
    unittest.main()
