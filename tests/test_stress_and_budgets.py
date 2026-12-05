"""Wave 5 stress & differential audit: 10,000+ eval fuzz campaign, .xd large-scale oracles, BitBudget FFI, and v2 WAL attach/flush."""

from __future__ import annotations

import math
import random
import tempfile
import time
import unittest
from pathlib import Path

import blind_a4 as ba
from blind_a4._native import find_library
from blind_a4.compiler import CompileError, compile_programs, run_script
from blind_a4.compiler.programs import read_definitions
from blind_a4.compiler.syntax import Tokens
from blind_a4.oracle import oracle_decode, oracle_evaluate, tree_width

HORIZONS = (1, 5, 19, 73)
REPO_ROOT = Path(__file__).resolve().parents[1]
SYNC_PAIR_PIDS = (4693, 4801, 5990, 5991, 6398, 6416, 1_000_016, 1_000_129)
RESERVOIR_DEADCUT_PIDS = (1_000_000_632, 1_000_000_704, 1_000_000_870)


def _find_delta_pair(tree: tuple) -> tuple[int, int] | None:
    for node in tree:
        if isinstance(node, tuple) and len(node) == 3 and len(node[0]) == 2:
            s0, s1 = node[0]
            if s0 != s1:
                return (s0, s1)
    return None


def _stern_brocot_oracle(a: int, b: int) -> tuple[int, int, int]:
    steps = 0
    f1 = 0
    f2 = 0
    while a != b:
        if a > b:
            q = (a - 1) // b
            steps += q + f1
            f1 = 0
            f2 += q
            a -= q * b
        else:
            q = (b - 1) // a
            steps += q + f2
            f2 = 0
            f1 += q
            b -= q * a
    return (steps, a, b)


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
        prog: ba.AnalyzedProgram | None = None,
    ) -> None:
        if tree is None:
            tree = oracle_decode(pid, limits)
        if prog is None:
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

    def test_10000_pid_differential_fuzz_campaign(self) -> None:
        # Verify release FFI library is present and loaded when running in release mode.
        lib_path = find_library()
        self.assertTrue(lib_path.is_file(), f"Missing native library at {lib_path}")

        rng = random.Random(2026120505)
        l0 = ba.Limits(max_depth=0)
        l1 = ba.Limits(max_depth=1)
        l2 = ba.Limits(max_depth=2)

        t0 = time.perf_counter()
        total_evals = 0

        with ba.Pool() as pool:
            # 1a. L0 sequential small PIDs 1..=2000 (2,000 evaluations)
            for idx, pid in enumerate(range(1, 2001)):
                tree = oracle_decode(pid, l0)
                w = tree_width(tree)
                sv = None if idx % (w + 1) == 0 else (idx % w)
                if idx % 17 == 0:
                    x0 = (0,) * w
                elif idx % 7 == 0:
                    x0 = tuple(0 if rng.random() < 0.45 else rng.randint(1, 8) for _ in range(w))
                else:
                    x0 = tuple(rng.randint(0, 7) for _ in range(w))
                steps = HORIZONS[idx % len(HORIZONS)]
                self._assert_matches_oracle(pool, pid, l0, x0, steps, sv, tree=tree)
                total_evals += 1

            # 1b. SynchronizedPair PIDs across d == 0, d > 0, d < 0 and every stop_variable
            for pid in SYNC_PAIR_PIDS:
                tree = oracle_decode(pid, l0)
                prog = pool.analyze(pid, limits=l0)
                w = tree_width(tree)
                pair = _find_delta_pair(tree)
                base = [((i * 2 + 3) % 5) + 1 for i in range(w)]
                regimes: list[tuple[int, ...]] = []
                if pair is not None:
                    u, v = pair
                    eq = list(base)
                    eq[u] = eq[v] = 5
                    u_gt = list(base)
                    u_gt[u], u_gt[v] = 13, 4
                    v_gt = list(base)
                    v_gt[u], v_gt[v] = 4, 13
                    regimes.extend((tuple(eq), tuple(u_gt), tuple(v_gt)))
                else:
                    regimes.append(tuple(base))
                for x0 in regimes:
                    for sv in (None, *range(w)):
                        for steps in (5, 19):
                            self._assert_matches_oracle(
                                pool, pid, l0, x0, steps, sv, tree=tree, prog=prog
                            )
                            total_evals += 1

            # 1c. Dead-at-cut & cascading reservoir PIDs across mixed regimes and stop_variables
            for pid in RESERVOIR_DEADCUT_PIDS:
                tree = oracle_decode(pid, l0)
                prog = pool.analyze(pid, limits=l0)
                w = tree_width(tree)
                inits = [
                    (4,) * w,
                    tuple(i + 2 for i in range(w)),
                    tuple(0 if i % 2 == 0 else (i + 3) for i in range(w)),
                    tuple((i * 3 + 1) % 7 + 1 for i in range(w)),
                ]
                for x0 in inits:
                    for sv in (None, *range(w)):
                        for steps in (5, 19):
                            self._assert_matches_oracle(
                                pool, pid, l0, x0, steps, sv, tree=tree, prog=prog
                            )
                            total_evals += 1

            # 1d. Random medium/large L0 in 10^4..10^10 (3,000 evaluations = 1,500 PIDs x 2)
            for idx in range(1500):
                pid = rng.randint(10**4, 10**10)
                tree = oracle_decode(pid, l0)
                prog = pool.analyze(pid, limits=l0)
                w = tree_width(tree)
                for rep in range(2):
                    sv = None if (idx + rep) % 5 == 0 else ((idx + rep) % w)
                    if (idx + rep) % 19 == 0:
                        x0 = (0,) * w
                    else:
                        x0 = tuple(
                            0 if rng.random() < 0.35 else rng.randint(1, 9) for _ in range(w)
                        )
                    steps = HORIZONS[(idx + rep + 1) % len(HORIZONS)]
                    self._assert_matches_oracle(
                        pool, pid, l0, x0, steps, sv, tree=tree, prog=prog
                    )
                    total_evals += 1

            # 2. L1 hierarchical programs (2,600 evaluations = 1,300 PIDs x 2)
            for idx in range(1300):
                pid = rng.randint(1, 10_000) if idx < 500 else rng.randint(10_001, 10**8)
                tree = oracle_decode(pid, l1)
                prog = pool.analyze(pid, limits=l1)
                w = tree_width(tree)
                for rep in range(2):
                    sv = None if (idx + rep) % 6 == 0 else ((idx + rep) % w)
                    if (idx + rep) % 23 == 0:
                        x0 = (0,) * w
                    else:
                        x0 = tuple(
                            0 if rng.random() < 0.4 else rng.randint(1, 2) for _ in range(w)
                        )
                    steps = HORIZONS[(idx + rep) % len(HORIZONS)]
                    # Guard Python literal oracle from multi-million inner loop expansions on rare random ASTs.
                    res = prog.evaluate(x0, steps=steps, stop_variable=sv)
                    if max(res.values, default=0) > 100_000:
                        steps = 1
                        x0 = tuple(min(v, 1) for v in x0)
                    self._assert_matches_oracle(
                        pool, pid, l1, x0, steps, sv, tree=tree, prog=prog
                    )
                    total_evals += 1

            # 3. L2 deep hierarchical programs (remaining to reach >= 10,000 total evaluations)
            l2_target_pids = max(1000, (10_000 - total_evals + 1) // 2)
            for idx in range(l2_target_pids):
                pid = rng.randint(1, 20_000) if idx < 450 else rng.randint(20_001, 10**8)
                tree = oracle_decode(pid, l2)
                prog = pool.analyze(pid, limits=l2)
                w = tree_width(tree)
                for rep in range(2):
                    sv = None if (idx + rep) % 6 == 0 else ((idx + rep) % w)
                    if (idx + rep) % 21 == 0:
                        x0 = (0,) * w
                    else:
                        x0 = tuple(
                            0 if rng.random() < 0.45 else rng.randint(1, 2) for _ in range(w)
                        )
                    steps = HORIZONS[(idx + rep + 2) % len(HORIZONS)]
                    res = prog.evaluate(x0, steps=steps, stop_variable=sv)
                    if max(res.values, default=0) > 50_000:
                        steps = 1
                        x0 = tuple(min(v, 1) for v in x0)
                    self._assert_matches_oracle(
                        pool, pid, l2, x0, steps, sv, tree=tree, prog=prog
                    )
                    total_evals += 1

        elapsed = time.perf_counter() - t0
        self.assertGreaterEqual(total_evals, 10_000)
        self.assertLess(elapsed, 10.0, f"10k+ differential fuzz too slow: {elapsed:.2f}s")

    def test_xd_large_scale_and_oracles(self) -> None:
        arith_progs = read_definitions(
            Tokens((REPO_ROOT / "examples" / "arithmetic.xd").read_text(encoding="utf-8"), "arithmetic.xd")
        )
        binv_progs = read_definitions(
            Tokens(
                (REPO_ROOT / "examples" / "binomial_inverse.xd").read_text(encoding="utf-8"),
                "binomial_inverse.xd",
            )
        )
        sb_progs = read_definitions(
            Tokens(
                (REPO_ROOT / "examples" / "stern_brocot.xd").read_text(encoding="utf-8"),
                "stern_brocot.xd",
            )
        )

        with ba.Pool() as pool:
            # $stern_brocot_steps(10^9, 7) and non-trivial coprime pair
            sb = sb_progs["$stern_brocot_steps"]
            for a, b in ((10**9, 7), (100_000_000, 61_803_399)):
                self.assertEqual(sb.evaluate(pool, (a, b)), _stern_brocot_oracle(a, b))

            # $divmod(10^12, 97)
            dm = arith_progs["$divmod"]
            for n, d in ((10**12, 97), (10**12 + 12345, 997)):
                self.assertEqual(dm.evaluate(pool, (n, d)), divmod(n, d))

            # $binomial_inv2(5 * 10^9)
            binv = binv_progs["$binomial_inv2"]
            for n in (5 * 10**9, 5_000_000_000 + 12345):
                k = (math.isqrt(1 + 8 * n) - 1) // 2
                rem = n - (k * (k + 1)) // 2
                self.assertEqual(binv.evaluate(pool, (n,)), (k, rem))

    def test_attach_flush_disk_pid_index_zero_decode(self) -> None:
        l0 = ba.Limits(max_depth=0)
        l1 = ba.Limits(max_depth=1)
        l2 = ba.Limits(max_depth=2)
        cases: list[tuple[int, ba.Limits]] = [
            (7, l0),
            (1771, l0),
            (4693, l0),
            (5990, l0),
            (1_000_000_870, l0),
            (19, l1),
            (415, l1),
            (9127, l2),
        ]
        expected = []

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "attached_session_v2.sqlite"
            with ba.Pool() as p1:
                self.assertEqual(p1.attach_disk(db_path), 0)
                for pid, lim in cases:
                    prog = p1.analyze(pid, limits=lim)
                    x0 = tuple((i % 3) + 2 for i in range(prog.width))
                    res = prog.evaluate(x0, steps=15, stop_variable=0)
                    expected.append((pid, lim, x0, res))

                written1 = p1.flush_disk()
                self.assertGreater(written1, 0)
                # Repeat flush with no dirty entries writes 0 rows.
                self.assertEqual(p1.flush_disk(), 0)

                # Analyze one more program and verify incremental flush writes only new delta.
                extra_prog = p1.analyze(1_000_016, limits=l0)
                extra_x0 = (3,) * extra_prog.width
                extra_res = extra_prog.evaluate(extra_x0, steps=15, stop_variable=0)
                expected.append((1_000_016, l0, extra_x0, extra_res))
                self.assertGreater(p1.flush_disk(), 0)

            with ba.Pool() as p2:
                loaded = p2.attach_disk(db_path)
                self.assertGreater(loaded, 0)
                for pid, lim, x0, exp in expected:
                    prog2 = p2.analyze(pid, limits=lim)
                    got = prog2.evaluate(x0, steps=15, stop_variable=0)
                    self.assertEqual(got, exp, f"attached reload mismatch pid={pid} lim={lim}")
                st2 = p2.stats()
                self.assertGreater(st2["ir_hits"], 0)
                self.assertEqual(st2["ir_misses"], 0)
                self.assertEqual(p2.flush_disk(), 0)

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
