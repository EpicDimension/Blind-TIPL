"""Tests for `.xd` compiler syntax, imports sandbox, optimizer, and `examples/*.xd`."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import blind_a4 as ba
from blind_a4.compiler import (
    CompileError,
    compile_expression,
    compile_programs,
    compile_tree,
    decompile,
    format_program,
    format_tree,
    run_script,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class CompilerXdTests(unittest.TestCase):
    def test_tree_and_program_roundtrip(self) -> None:
        self.assertEqual(decompile(5633207), "[0\n\t[1 (2)]]\n(3)\n")
        pid, mapping = compile_tree("[a [b (c)]] (d)")
        self.assertEqual(pid, 5633207)
        self.assertEqual(mapping, {"a": 0, "b": 1, "c": 2, "d": 3})
        self.assertEqual(format_tree("[a [b (c)]] (d)"), "[0\n\t[1 (2)]]\n(3)\n")

        progs = compile_programs(
            """
            program $add(x,y) {
                0=[r]
                (x||r)
                (y||r)
            }
            """
        )
        self.assertIn("$add", progs)
        formatted = format_program(progs["$add"])
        self.assertIn("program $add(", formatted)
        expr_opt = compile_expression("$add(7, 9)", progs, optimize=True)
        expr_raw = compile_expression("$add(7, 9)", progs, optimize=False)
        self.assertLessEqual(expr_opt.pid, expr_raw.pid)

    def test_import_sandbox_rejects_escape_and_cycles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            main_f = root / "main.xd"
            with self.assertRaises(CompileError):
                list(run_script('import "../secret.xd"\n0', ba.Pool(), path=main_f))
            a = root / "a.xd"
            b = root / "b.xd"
            a.write_text('import "b.xd"\n', encoding="utf-8")
            b.write_text('import "a.xd"\n', encoding="utf-8")
            with ba.Pool() as pool:
                with self.assertRaises(CompileError):
                    list(run_script(a.read_text(encoding="utf-8"), pool, path=a))

    def test_real_examples_exact_results(self) -> None:
        expected = {
            "arithmetic.xd": [(16,), (132,), (8, 3), (63,)],
            "binomial_inverse.xd": [(5050,), (100, 0), (31, 4)],
            "stern_brocot.xd": [(9, 1, 1), (11, 1, 1), (11, 5, 5)],
            "counter_machine.xd": [(17, 43, 7, 1), (10, 50, 7, 0), (70, 30, 7, 1), (100, 0, 7, 1)],
        }
        with ba.Pool() as pool:
            for name, exp in expected.items():
                p = REPO_ROOT / "examples" / name
                out = list(run_script(p.read_text(encoding="utf-8"), pool, path=p))
                self.assertEqual(out, exp, f"mismatch in example {name}")


if __name__ == "__main__":
    unittest.main()
