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
    evaluate_expression,
    evaluate_parsed_expression,
    format_program,
    format_tree,
    run_script,
)
from blind_a4.compiler.expressions import compile_parsed_expression
from blind_a4.compiler.script import _validate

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
                src = p.read_text(encoding="utf-8")
                out = list(run_script(src, pool, path=p))
                self.assertEqual(out, exp, f"mismatch in example {name}")

                # Verify bit-for-bit parity against monolithic compile_parsed_expression.
                compiled_out = []
                globals_by_scope: dict[int, dict[str, tuple[int, ...]]] = {}
                for expr in _validate(src, p.resolve()):
                    values = globals_by_scope.setdefault(expr.scope, {})
                    prog = compile_parsed_expression(
                        expr.actions,
                        all_outputs=True,
                        globals=values,
                    )
                    res = prog.evaluate(pool)
                    direct = evaluate_parsed_expression(
                        expr.actions,
                        pool,
                        all_outputs=True,
                        globals=values,
                    )
                    self.assertEqual(direct, res, f"parity mismatch in {name}")
                    if expr.target is None:
                        compiled_out.append(res)
                    else:
                        values[expr.target] = res
                self.assertEqual(out, compiled_out, f"script vs compiled mismatch in {name}")

    def test_evaluate_expression_parity_and_globals(self) -> None:
        progs = compile_programs(
            """
            program $const42() {
                0=[r]
                42=[c]
                (c||r)
            }
            program $pair() {
                0=[a, b]
                3=[x]
                5=[y]
                (x||a)
                (y||b)
            }
            program $add(x, y) {
                0=[r]
                (x||r)
                (y||r)
            }
            program $mul(x, y) {
                0=[r]
                [x (y||r, t) (t||y)]
            }
            program $divmod(n, d) {
                0=[q, rem]
                1=[one, go]
                (n||rem, t)
                [t|go
                    (rem, d||u)
                    (one||ok, one_bak)
                    (one_bak||one)
                    (ok|d|trash)
                    (u|d|rem, d_add)
                    (u||d)
                    (d_add||d)
                    (go||trash)
                    (ok||go, q)
                ]
            }
            """
        )
        cases = [
            ("0", None),
            ("1", None),
            ("42", None),
            ("$const42()", None),
            ("$pair()", None),
            ("$pair().0", None),
            ("$pair().1", None),
            ("$add($const42(), $pair().1)", None),
            ("$add($mul(6, 7), $divmod(100, 9).1)", None),
            ("$divmod($add($mul(6, 7), 5), 10)", None),
            ("$divmod($add($mul(6, 7), 5), 10).1", None),
            ("$q", {"$q": (6, 1)}),
            ("$q.0", {"$q": (6, 1)}),
            ("$q.1", {"$q": (6, 1)}),
            ("$add($q, $q.1)", {"$q": (6, 1)}),
            ("$divmod($mul($q, 10), $add($q.1, 3))", {"$q": (6, 1)}),
        ]
        with ba.Pool() as pool:
            for source, globs in cases:
                for all_outputs in (False, True):
                    expected = compile_expression(
                        source,
                        progs,
                        globals=globs,
                        all_outputs=all_outputs,
                    ).evaluate(pool)
                    actual = evaluate_expression(
                        source,
                        progs,
                        pool,
                        globals=globs,
                        all_outputs=all_outputs,
                    )
                    self.assertEqual(
                        actual,
                        expected,
                        f"parity mismatch for {source!r} all_outputs={all_outputs}",
                    )

            script = """
            program $divmod(n, d) {
                0=[q, rem]
                1=[one, go]
                (n||rem, t)
                [t|go
                    (rem, d||u)
                    (one||ok, one_bak)
                    (one_bak||one)
                    (ok|d|trash)
                    (u|d|rem, d_add)
                    (u||d)
                    (d_add||d)
                    (go||trash)
                    (ok||go, q)
                ]
            }
            program $add(x, y) {
                0=[r]
                (x||r)
                (y||r)
            }
            $q = $divmod(25, 4)
            $q
            $q.0
            $q.1
            $add($q, $q.1)
            """
            self.assertEqual(list(run_script(script, pool)), [(6,), (6,), (1,), (7,)])

            # Repeated calls reuse cached analysis cleanly across calls, and closed pools fail cleanly.
            self.assertEqual(progs["$add"].evaluate(pool, (20, 22)), (42,))
            self.assertEqual(progs["$add"].evaluate(pool, (1, 2)), (3,))

        with self.assertRaises(RuntimeError):
            progs["$add"].evaluate(pool, (1, 2))


if __name__ == "__main__":
    unittest.main()
