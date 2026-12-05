"""Differential engine tests: Rust `Pool` vs literal `oracle_evaluate` across >= 500 queries."""

from __future__ import annotations

import random
import unittest

import blind_a4 as ba
from blind_a4.oracle import oracle_decode, oracle_evaluate, tree_width


class EngineDifferentialTests(unittest.TestCase):
    def _assert_matches_oracle(self, pool: ba.Pool, pid: int, limits: ba.Limits, x0, steps: int, sv):
        tree = oracle_decode(pid, limits)
        prog = pool.analyze(pid, limits=limits)
        self.assertEqual(prog.width, tree_width(tree))

        res = prog.evaluate(x0, steps=steps, stop_variable=sv)
        o_vals, o_steps, o_fz, o_term = oracle_evaluate(tree, x0, steps=steps, stop_variable=sv)

        self.assertEqual(res.values, o_vals, f"values mismatch pid={pid} lim={limits} x0={x0} T={steps} sv={sv}")
        self.assertEqual(res.steps, o_steps, f"steps mismatch pid={pid} lim={limits} x0={x0} T={steps} sv={sv}")
        self.assertEqual(res.terminated, o_term, f"term mismatch pid={pid}")
        if o_term:
            self.assertEqual(res.first_zero.kind, "found")
            self.assertEqual(res.first_zero.step, o_fz)
        else:
            self.assertIn(res.first_zero.kind, ("up_to", "never", "found"))
            if res.first_zero.kind == "found":
                self.assertGreater(res.first_zero.step, steps)

    def test_l0_and_d0_differential_corpus(self) -> None:
        rng = random.Random(42)
        queries = 0
        with ba.Pool() as pool:
            # 1. Canonical L0 D0, guarded D0, finite supply, and resource loops (incl. 1771, 1879, 2402, 2420)
            l0_pids = list(range(1, 90)) + [1771, 1879, 2402, 2420] + [rng.randint(100, 10**6) for _ in range(40)]
            l0 = ba.Limits(max_depth=0)
            for pid in l0_pids:
                tree = oracle_decode(pid, l0)
                w = tree_width(tree)
                for _ in range(3):
                    x0 = tuple(rng.randint(0, 7) for _ in range(w))
                    sv = None if rng.random() < 0.4 else rng.randrange(w)
                    T = rng.choice([0, 1, 5, 25])
                    self._assert_matches_oracle(pool, pid, l0, x0, T, sv)
                    queries += 1

            # 2. Multi-level hierarchies (CALLs with timers, guards, counters, nested levels)
            can_pids = list(range(1, 50)) + [415, 11151, 245319, 5633207] + [
                rng.randint(100, 500_000) for _ in range(30)
            ]
            for pid in can_pids:
                tree = oracle_decode(pid)
                w = tree_width(tree)
                for _ in range(2):
                    x0 = tuple(rng.randint(0, 4) for _ in range(w))
                    sv = None if rng.random() < 0.5 else rng.randrange(w)
                    T = rng.choice([1, 4, 15])
                    self._assert_matches_oracle(pool, pid, ba.Limits(), x0, T, sv)
                    queries += 1

        self.assertGreaterEqual(queries, 500)

    def test_bigint_u64_overflow_fallback_and_large_horizons(self) -> None:
        # Doubling loop: (0 -> 1, 2), (1 -> 0), (2 -> 0) -> x0' = 2*x0
        def r(s, g=(), t=()):
            return (s, g, t)
        double_tree = (r((0,), (), (1, 2)), r((1,), (), (0,)), r((2,), (), (0,)))
        pid, order = ba.encode(double_tree)
        with ba.Pool(max_value_bits=4096) as pool:
            prog = pool.analyze(pid)
            init = [0] * prog.width
            init[order[0]] = 1
            res = prog.evaluate(init, steps=100, stop_variable=order[0])
            self.assertEqual(res.values[order[0]], 1 << 100)
            self.assertEqual(res.first_zero.kind, "never")

    def test_t1_and_large_t_inductive_and_resource_scales(self) -> None:
        # PID 1771 in L0: ((0 -> 1), (1, 2 -> 0))
        # With x0=1, x1=3, x2=10**12: each pass drains 4 from x2 until t = 250_000_000_000!
        with ba.Pool() as pool:
            l0 = ba.Limits(max_depth=0)
            prog = pool.analyze(1771, limits=l0)
            init = (1, 3, 10**12)
            self._assert_matches_oracle(pool, 1771, l0, init, 200, 2)
            res_big = prog.evaluate(init, steps=10**12, stop_variable=2)
            self.assertTrue(res_big.terminated)
            self.assertEqual(res_big.steps, 250_000_000_000)
            self.assertEqual(res_big.first_zero, ba.StopResult("found", 250_000_000_000))
            self.assertEqual(res_big.values[2], 0)


if __name__ == "__main__":
    unittest.main()
