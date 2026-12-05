"""CLI coverage census and seeded differential fuzz suite tests."""

from __future__ import annotations

import json
import random
import subprocess
import sys
import unittest
from pathlib import Path

import blind_a4 as ba
from blind_a4.oracle import oracle_decode, oracle_evaluate, tree_width

REPO_ROOT = Path(__file__).resolve().parents[1]


def _blind_exe_path() -> Path:
    name = "blind.exe" if sys.platform == "win32" else "blind"
    return REPO_ROOT / "target" / "release" / name


class CensusAndFuzzTests(unittest.TestCase):
    def test_cli_census_l0_500_json(self) -> None:
        exe = _blind_exe_path()
        self.assertTrue(exe.is_file(), f"Missing release binary at {exe}")
        proc = subprocess.run(
            [str(exe), "census", "--l0", "--start", "1", "--count", "500", "--samples", "4", "--json"],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data["start"], "1")
        self.assertEqual(data["count"], 500)
        self.assertEqual(data["total_decoded"], 500)
        self.assertEqual(data["decode_errors"], 0)
        total = sum(entry["count"] for entry in data["classes"])
        self.assertEqual(total, 500)
        for entry in data["classes"]:
            self.assertGreater(entry["count"], 0)
            self.assertGreaterEqual(len(entry["samples"]), 1)
            self.assertLessEqual(len(entry["samples"]), 4)

    def test_cli_census_markdown(self) -> None:
        exe = _blind_exe_path()
        proc = subprocess.run(
            [str(exe), "census", "--start", "1", "--count", "100"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("| Engine Class |", proc.stdout)
        self.assertIn("decoded=100", proc.stdout)

    def _assert_matches_oracle(
        self,
        pool: ba.Pool,
        pid: int,
        limits: ba.Limits,
        x0: tuple[int, ...],
        steps: int,
        sv: int | None,
    ) -> None:
        tree = oracle_decode(pid, limits)
        prog = pool.analyze(pid, limits=limits)
        self.assertEqual(prog.width, tree_width(tree))

        res = prog.evaluate(x0, steps=steps, stop_variable=sv)
        o_vals, o_steps, o_fz, o_term = oracle_evaluate(tree, x0, steps=steps, stop_variable=sv)

        self.assertEqual(
            res.values,
            o_vals,
            f"values mismatch pid={pid} lim={limits} x0={x0} T={steps} sv={sv}",
        )
        self.assertEqual(
            res.steps,
            o_steps,
            f"steps mismatch pid={pid} lim={limits} x0={x0} T={steps} sv={sv}",
        )
        self.assertEqual(res.terminated, o_term, f"terminated mismatch pid={pid}")
        if o_term:
            self.assertEqual(res.first_zero.kind, "found")
            self.assertEqual(res.first_zero.step, o_fz)
        else:
            self.assertIn(res.first_zero.kind, ("up_to", "never", "found"))
            if res.first_zero.kind == "found":
                self.assertGreater(res.first_zero.step, steps)

    def test_seeded_differential_fuzz_suite(self) -> None:
        rng = random.Random(20261205)
        l0 = ba.Limits(max_depth=0)
        l1 = ba.Limits(max_depth=1)
        l2 = ba.Limits(max_depth=2)

        l0_small = rng.sample(range(1, 2001), 80)
        l0_medium = [rng.randint(2001, 10**8) for _ in range(70)]
        l1_pids = [rng.randint(1, 5000) for _ in range(30)] + [
            rng.randint(5001, 10**7) for _ in range(30)
        ]
        l2_pids = [rng.randint(1, 5000) for _ in range(30)] + [
            rng.randint(5001, 10**7) for _ in range(30)
        ]

        total_pids = 0
        with ba.Pool() as pool:
            for pid in l0_small:
                w = tree_width(oracle_decode(pid, l0))
                x0 = tuple(rng.randint(0, 5) for _ in range(w))
                sv = rng.choice([None, 0, rng.randrange(w)])
                steps = rng.choice([1, 7, 50, 200])
                self._assert_matches_oracle(pool, pid, l0, x0, steps, sv)
                total_pids += 1

            for pid in l0_medium:
                w = tree_width(oracle_decode(pid, l0))
                x0 = tuple(rng.randint(0, 4) for _ in range(w))
                sv = rng.choice([None, 0, rng.randrange(w)])
                steps = rng.choice([1, 7, 50, 200])
                self._assert_matches_oracle(pool, pid, l0, x0, steps, sv)
                total_pids += 1

            for pid in l1_pids:
                w = tree_width(oracle_decode(pid, l1))
                x0 = tuple(rng.randint(0, 2) for _ in range(w))
                sv = rng.choice([None, 0, rng.randrange(w)])
                steps = rng.choice([1, 7, 50, 200])
                self._assert_matches_oracle(pool, pid, l1, x0, steps, sv)
                total_pids += 1

            for pid in l2_pids:
                w = tree_width(oracle_decode(pid, l2))
                x0 = tuple(rng.randint(0, 1) for _ in range(w))
                sv = rng.choice([None, 0, rng.randrange(w)])
                steps = rng.choice([1, 7, 50, 200])
                self._assert_matches_oracle(pool, pid, l2, x0, steps, sv)
                total_pids += 1

        self.assertGreaterEqual(total_pids, 250)


if __name__ == "__main__":
    unittest.main()
