"""Cross-check the textual compiler against the PID codec and both engines."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import gc
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
import weakref
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from pid import Call, InstructionLimitError, decode, encode, instruction_budget
from compiler import (
    BASE64_ALPHABET,
    CompileError,
    compile_expression,
    compile_program,
    compile_programs,
    compile_tree,
    decompile,
    format_program,
    format_tree,
    run_script,
)
from compiler.backends import EvaluationError, GmpEvaluator, PythonEvaluator, WorkerMemoryError
from native_test_paths import native_executable


EXPRESSIONS = """\
program $dup(x) {
    0=[a,b]
    (x||a,b)
}
program $add(x,y) {
    0=[r]
    (x||r)
    (y||r)
}
program $tick(t,x) {
    0=[c,y,c]
    1=[g]
    [t|g|c (x||y)]
}
program $difference(x,y) {
    0=[x,y,b]
    (x,y||b)
}
program $identity(x) {
    0=[x]
    (z|x)
}
program $seed() {
    0=[c]
    123=[c]
    (z|c)
}
program $guarded(t,g,x) {
    0=[c,t,r]
    [t|g|c (g) (x||r)]
}
program $carried(t,x) {
    0=[r]
    [t (a||r) (x||a,tmp) (tmp||x)]
}
program $nested(t,u,g) {
    0=[r,c]
    [t|g|c
        [u (g||r)]]
}
"""

ROOT = Path(__file__).resolve().parents[1]


def native_engine():
    path = native_executable("d0", variable="D0_CPP_EXE")
    return path if path.is_file() else None


class TreeCompilerTests(unittest.TestCase):
    def test_published_pid_vectors_and_canonical_layout(self):
        vectors = {
            1: "(0)\n",
            19: "[0 (1)]\n",
            415: "[0\n\t[1 (2)]]\n",
            11151: "[0 (1)]\n(2)\n",
            245319: "[0\n\t[1 (2)]\n\t(3)]\n",
            5633207: "[0\n\t[1 (2)]]\n(3)\n",
            38787614386211321558730:
                "[0|1|2\n\t(3||4)\n\t[5 (6||7)]\n\t[8\n\t\t[9 (10)]]]\n(1||2)\n",
        }
        for pid, source in vectors.items():
            with self.subTest(pid=pid):
                self.assertEqual(decompile(pid), source)
                self.assertEqual(compile_tree(source)[0], pid)
                self.assertEqual(format_tree(source), source)

    def test_spelling_order_and_roles(self):
        self.assertEqual(compile_tree("(99,2) (99)"), (508, {"99": 0, "2": 1}))
        self.assertEqual(compile_tree("(2,99) (99)"), (992, {"2": 0, "99": 1}))
        source = "(\t01,1|a$|_B,Ab)\r\n[Q||\t (a$|01|1) (_B|)]"
        canonical = "(0,1|2|3,4)\n[5 (2|0|1) (3)]\n"
        self.assertEqual(format_tree(source), canonical)
        self.assertEqual(compile_tree(source)[1], {
            "01": 0, "1": 1, "a$": 2, "_B": 3, "Ab": 4, "Q": 5,
        })
        self.assertEqual(compile_tree(canonical)[0], compile_tree(source)[0])

    def test_random_wide_pid_and_deep_tree_roundtrips(self):
        rng = random.Random(12867)
        for bits in (64, 128, 512, 4096):
            for _ in range(8):
                pid = 1 << bits | rng.getrandbits(bits)
                with self.subTest(bits=bits, pid=pid):
                    canonical = decompile(pid)
                    self.assertEqual(compile_tree(canonical)[0], pid)
                    self.assertEqual(format_tree(canonical), canonical)

        depth = 1700
        row = lambda label: ((label,), (), ())
        tree = (row(depth),)
        for label in range(depth-1, -1, -1):
            tree = (Call(row(label), tree),)
        pid, _ = encode(tree)
        canonical = decompile(pid)
        self.assertTrue(canonical.endswith(f"({depth})" + "]"*depth + "\n"))
        self.assertEqual(compile_tree(canonical)[0], pid)

    def test_rejects_invalid_shapes_duplicates_and_ancestor_controls(self):
        rejected = (
            "", "()", "(a,a)", "(a|b|a)", "(a,b,c)", "(a|b,c,d)", "(a||b,c,d)",
            "[t]", "[t,u (x)]", "[t|g,h (x)]", "[t||a,b (x)]", "[t|g|t (x)]",
            "[t (x|t)]", "[t||c [u (x||c)]]", "[t|g|c [u||t (g)]]",
            "[t (x)", "[t (x))]", "(a b)", "(a,)", "(á)", "(a-b)", "(a) []",
        )
        for source in rejected:
            with self.subTest(source=source), self.assertRaises(CompileError):
                compile_tree(source)

    def test_guard_of_ancestor_remains_accessible(self):
        source = "[timer|guard|counter [other (x|guard)]]"
        self.assertEqual(format_tree(source), "[0|1|2\n\t[3 (4|1)]]\n")

    def test_comments_are_whitespace_and_do_not_change_the_pid(self):
        source = "# raíz\r\n[t # temporizador\r\n(x||# destino\n y)] # fin"
        self.assertEqual(compile_tree(source), compile_tree("[t (x||y)]"))
        self.assertEqual(format_tree(source), "[0 (1||2)]\n")

    def test_error_has_source_location(self):
        with self.assertRaises(CompileError) as caught:
            compile_tree("[t\r\n\t(x|t)]")
        error = caught.exception
        self.assertEqual((error.line, error.column), (2, 5))
        self.assertIn("1:2", str(error))


class ProgramCompilerTests(unittest.TestCase):
    def test_in_process_evaluator_releases_pool_and_reopens(self):
        evaluator = PythonEvaluator(isolated=False)
        self.assertEqual(evaluator.apply(7, (3, 4)), (0, 7))
        first_pool = weakref.ref(evaluator._pool)
        evaluator.close()
        evaluator.close()
        gc.collect()
        self.assertIsNone(first_pool())

        with evaluator.session():
            self.assertEqual(evaluator.apply(7, (2, 6)), (0, 8))
            reopened_pool = weakref.ref(evaluator._pool)
        gc.collect()
        self.assertIsNone(reopened_pool())

    def test_base64_alphabet_order(self):
        self.assertEqual(BASE64_ALPHABET, "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ$abcdefghijklmnopqrstuvwxyz_")

    def test_metadata_uses_tree_coordinates_and_formats_idempotently(self):
        source = """
            program $base(p, enabled) {
                00=[r,p,c,r]
                9=[a] 2=[c] 2=[d]
                (p||r)
                (a|enabled|r)
                (c||d)
            }
        """
        program = compile_program(source)
        self.assertEqual(program.name, "$base")
        self.assertEqual(program.pid, compile_tree("(p||r)(a|enabled|r)(c||d)")[0])
        self.assertEqual(program.width, 6)
        self.assertEqual(program.parameters, (0, 3))
        self.assertEqual(program.constants, ((2, 9), (4, 2), (5, 2)))
        self.assertEqual(program.outputs, (1, 0, 4, 1))
        self.assertEqual(program.initial_values((3, 1)), (3, 0, 9, 1, 2, 2))
        self.assertEqual(program.evaluate(PythonEvaluator(), (3, 1)), (12, 0, 0, 12))
        canonical = format_program(program)
        self.assertEqual(format_program(source), canonical)
        self.assertEqual(format_program(canonical), canonical)
        self.assertLess(canonical.index("2=["), canonical.index("9=["))
        self.assertIn("0=[1,0,4,1]", canonical)
        self.assertEqual(compile_program(canonical).initial_values((3, 1)),
                         program.initial_values((3, 1)))

    def test_result_can_return_parameter_or_constant_and_no_result_is_valid(self):
        programs = compile_programs(EXPRESSIONS + "program $silent() { (x) }")
        self.assertEqual(tuple(programs), (
            "$dup", "$add", "$tick", "$difference", "$identity", "$seed", "$guarded", "$carried", "$nested", "$silent",
        ))
        evaluator = PythonEvaluator()
        self.assertEqual(programs["$identity"].evaluate(evaluator, (10,)), (10,))
        self.assertEqual(programs["$seed"].evaluate(evaluator), (123,))
        self.assertEqual(programs["$silent"].evaluate(evaluator), ())

    def test_named_program_tree_equals_decoding_with_reordered_operands(self):
        source = """\
program $f(b,time) {
    0=[out,b,out]
    3=[guard]
    (b,a||u,v)
    [time|guard|counter [inner (v,u|guard|out)] (guard||v)]
    (v,u||out,counter)
}
"""
        artifact = compile_program(source)
        self.assertEqual(artifact.tree, decode(artifact.pid))
        self.assertEqual(artifact.parameters, (0, 4))
        self.assertEqual(artifact.outputs, (8, 0, 8))
        self.assertEqual(compile_program(format_program(artifact)), artifact)

    def test_named_deep_tree_and_contextual_instruction_limit(self):
        depth = 1300
        tree = "".join(f"[x{i} " for i in range(depth)) + "(source)" + "]" * depth
        source = f"program $deep() {{ {tree} }}"
        with instruction_budget(depth):
            with self.assertRaises(InstructionLimitError):
                compile_program(source)
        artifact = compile_program(source)
        node = artifact.tree
        for coordinate in range(depth):
            self.assertEqual(node[0].header, ((coordinate,), (), ()))
            node = node[0].body
        self.assertEqual(node, (((depth,), (), ()),))

    def test_rejects_invalid_programs(self):
        rejected = (
            "program $f(x,x) {(x)}",
            "program $f(x) {(y)}",
            "program $f() {1=[x] (y)}",
            "program $f() {0=[x] (y)}",
            "program $f(x) {1=[x] (x)}",
            "program $f() {1=[x,x] (x)}",
            "program $f() {1=[x] 2=[x] (x)}",
            "program $f() {0=[x] 0=[x] (x)}",
            "program $f() {1=[x] 0=[x] (x)}",
            "program $f() {(x) 1=[x]}",
            "program $f() {}",
            "program f() {(x)}",
            "program 1f() {(x)}",
            "program $() {(x)}",
            "program $f() {(x)} program $f() {(x)}",
        )
        for source in rejected:
            with self.subTest(source=source), self.assertRaises(CompileError):
                compile_programs(source)

    def test_external_prefix_keeps_internal_label_rules(self):
        program = compile_program("program $9($,01,1) {0=[x,01,1] ($|01,1|x)}")
        self.assertEqual(program.name, "$9")
        self.assertEqual(program.parameters, (0, 1, 2))
        self.assertEqual(program.evaluate(PythonEvaluator(), (7, 2, 3)), (7, 2, 3))
        self.assertEqual(compile_program(format_program(program)), program)


class ExpressionCompilerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.programs = compile_programs(EXPRESSIONS + "program $silent() { (x) }")

    def test_lowering_joins_coordinates_without_inventing_instructions(self):
        result = compile_expression("$add($dup(7).1,9)", self.programs, name="$computed", optimize=False)
        self.assertEqual(result.name, "$computed")
        self.assertEqual(result.pid, 2597795)
        self.assertEqual(decompile(result.pid), "(0||1,2)\n(2||3)\n(4||3)\n")
        self.assertEqual(result.parameters, ())
        self.assertEqual(result.initial_values(), (7, 0, 0, 0, 9))
        self.assertEqual(result.outputs, (3,))
        self.assertEqual(result.evaluate(PythonEvaluator()), (16,))
        recompiled = compile_program(format_program(result))
        self.assertEqual((recompiled.pid, recompiled.initial_values(), recompiled.outputs),
                         (result.pid, result.initial_values(), result.outputs))
        different_seed = compile_expression("$add($dup(2).1,9)", self.programs, optimize=False)
        self.assertEqual(different_seed.pid, result.pid)
        self.assertNotEqual(different_seed.initial_values(), result.initial_values())

    def test_deep_expression_does_not_use_the_python_recursion_limit(self):
        depth = 1500
        source = "$identity("*depth + "4" + ")"*depth
        result = compile_expression(source, self.programs, optimize=False)
        self.assertEqual(len(result.tree), depth)
        evaluator = PythonEvaluator()
        self.assertEqual(result.evaluate(evaluator), (4,))
        compact = compile_expression(source, self.programs)
        self.assertLess(compact.pid.bit_length(), result.pid.bit_length())
        self.assertEqual(compact.evaluate(evaluator), (4,))

    def test_removes_unused_output_and_reduces_pid(self):
        source = "$add($dup(7).1,9)"
        baseline = compile_expression(source, self.programs, optimize=False)
        compact = compile_expression(source, self.programs)
        self.assertLess(compact.pid.bit_length(), baseline.pid.bit_length())
        self.assertLess(compact.width, baseline.width)
        self.assertEqual((compact.pid, compact.initial_values(), compact.outputs),
                         (7, (9, 7), (1,)))
        self.assertEqual(compact.evaluate(PythonEvaluator()), (16,))
        self.assertEqual(compile_program(format_program(compact)), compact)

    def test_smaller_labeling_remaps_constants_and_output(self):
        programs = compile_programs(
            "program $f(a,b,c,d,e,f) {0=[b] (e,f||c,d) (d,e|a,c|b,f) (d|b|f,c)}"
        )
        compact = compile_expression("$f(2,3,1,2,2,1)", programs)
        self.assertLessEqual(compact.pid, 3088)
        self.assertEqual(compact.evaluate(PythonEvaluator()), (4,))
        self.assertEqual(compile_program(format_program(compact)), compact)

    def test_reused_encodings_keep_the_same_minimum_and_coordinate_ties(self):
        from compiler import optimize

        cases = ("$add($dup(7).1,9)", "$add($dup(8).1,10)", "$nested(5,4,9).1",
                 "$difference($tick(4,99).2,$tick(2,0)).2", "$guarded(5,9,8).1")
        for source in cases:
            with patch.object(optimize, "_encoding", encode):
                reference = compile_expression(source, self.programs, all_outputs=True)
            reused = compile_expression(source, self.programs, all_outputs=True)
            with self.subTest(source=source):
                self.assertEqual((reused.pid, reused.tree, reused.constants, reused.outputs),
                                 (reference.pid, reference.tree, reference.constants, reference.outputs))

        optimize._small_encoding.cache_clear()
        with patch.object(optimize, "encode", wraps=encode) as encoded:
            compile_expression(cases[0], self.programs)
            cold = encoded.call_count
            compile_expression(cases[1], self.programs)
            self.assertGreater(cold, 0)
            self.assertEqual(encoded.call_count, cold)

        tree = (((0,), (), (1,)),)
        pid, indices = optimize._encoding(tree)
        indices[0] = 123
        self.assertEqual(optimize._encoding(tree), (pid, {0: 0, 1: 1}))

    def test_encoding_reuse_retires_entries_and_skips_large_trees(self):
        from compiler import optimize

        optimize._small_encoding.cache_clear()
        for label in range(129):
            optimize._encoding((((label,), (), ()),))
        self.assertEqual(optimize._small_encoding.cache_info().currsize, 128)
        before = optimize._small_encoding.cache_info()
        for tree in ((((0,), (), ()),) * 65, (((1 << 80,), (), ()),)):
            self.assertEqual(optimize._encoding(tree), encode(tree))
        with self.assertRaises(ValueError):
            optimize._encoding(((tuple(range(513)), (), ()),))
        self.assertEqual(optimize._small_encoding.cache_info(), before)

    def test_literal_uses_smallest_pid_for_its_output(self):
        for literal, value, pid in (("0", 0, 1), ("0007", 7, 2)):
            with self.subTest(literal=literal):
                compact = compile_expression(literal, {})
                self.assertEqual(compact.pid, pid)
                self.assertEqual(compact.evaluate(PythonEvaluator()), (value,))

    def test_global_initializers_are_natural_in_both_lowering_modes(self):
        for optimize in (False, True):
            for value in (-1, True, "7"):
                for source in ("$global.1", "$dup($global.1)"):
                    with self.subTest(optimize=optimize, value=value, source=source):
                        with self.assertRaisesRegex(ValueError, r"global '\$global'.*nonnegative integers"):
                            compile_expression(source, self.programs, optimize=optimize,
                                               globals={"$global": (0, value)})
            for value in (0, 7):
                result = compile_expression("$global.1", self.programs, optimize=optimize,
                                            globals={"$global": (0, value)})
                expected = compile_expression(str(value), self.programs, optimize=optimize)
                self.assertEqual(result.to_dict(), expected.to_dict())

    def test_neighboring_additions_to_the_same_destination_can_commute(self):
        programs = compile_programs(
            "program $f(a,b,c,d,e,f) {0=[b] (b,e|a,f) (a|d|b) (d|e,f|b) (b,c|a,f|e)}"
        )
        compact = compile_expression("$f(2,3,1,3,2,3)", programs)
        self.assertLessEqual(compact.pid, 835100)
        self.assertEqual(compact.evaluate(PythonEvaluator()), (3,))

    def test_optimized_nested_expressions_match_unfused_calls(self):
        from test_hierarchy import literal_hierarchy

        rng = random.Random(29381)
        evaluator = PythonEvaluator()
        options = {
            name: program for name, program in self.programs.items() if program.outputs
        }

        def expression(depth, all_outputs=False):
            if depth == 0 or rng.randrange(4) == 0:
                value = rng.randrange(5)
                return str(value), (value,) if all_outputs else value
            name = rng.choice(tuple(options))
            program = options[name]
            children = [expression(depth-1) for _ in program.parameters]
            source = f"{name}({','.join(text for text, _ in children)})"
            values = program.initial_values(value for _, value in children)
            state = literal_hierarchy(program.tree, values, 1)[0]
            if all_outputs:
                return source, tuple(state[output] for output in program.outputs)
            slot = rng.randrange(len(program.outputs))
            return f"{source}.{slot}", state[program.outputs[slot]]

        reduced = 0
        for _ in range(100):
            source, value = expression(4)
            baseline = compile_expression(source, self.programs, optimize=False)
            compact = compile_expression(source, self.programs)
            with self.subTest(source=source):
                self.assertLessEqual(compact.pid.bit_length(), baseline.pid.bit_length())
                self.assertEqual(compact.evaluate(evaluator), (value,))
                reduced += compact.pid.bit_length() < baseline.pid.bit_length()
        self.assertGreater(reduced, 0)
        for _ in range(100):
            source, values = expression(4, all_outputs=True)
            baseline = compile_expression(source, self.programs, optimize=False, all_outputs=True)
            compact = compile_expression(source, self.programs, all_outputs=True)
            with self.subTest(source=source):
                self.assertLessEqual(compact.pid, baseline.pid)
                self.assertEqual(compact.evaluate(evaluator), values)
                self.assertEqual(compile_program(format_program(compact)), compact)

    def test_rejects_non_closed_or_invalid_expressions(self):
        rejected = (
            "", "dup(1)", "$missing(2)", "$add(1)", "$dup(1,2)", "$dup(x)", "$dup(-1)", "$dup(+1)",
            "$dup(1).2", "$dup(1).-1", "$dup(1).a", "$dup(1).0.1", "$dup(1,)", "1.0",
            "$add(1, $dup(2).2)", "$add(1,$dup(2)", "$silent()", "$dup(1) $dup(1)",
        )
        for source in rejected:
            with self.subTest(source=source), self.assertRaises(CompileError):
                compile_expression(source, self.programs)

    def check_evaluator(self, evaluator):
        cases = (
            ("$add($dup(7).1,9)", 16),
            ("$add($dup(0),$dup(0).1)", 0),
            ("$add($dup(01),$dup(01).1)", 2),
            ("$difference($tick(4,99).2,$tick(2,0)).2", 2),
            ("$add($tick(4,99).1,$tick(2,3).1)", 102),
            ("$add($identity(5),$seed())", 128),
            ("$tick(0,55).1", 0),
            ("$guarded(5,9,8)", 1),
            ("$guarded(5,9,8).1", 4),
            ("$guarded(5,9,8).2", 8),
            ("$carried(3,7)", 14),
            ("$nested(5,4,9).1", 1),
            ("$nested(5,0,9).1", 5),
            ("0", 0),
            ("1" + "0"*4350, 10**4350),
        )
        for source, expected in cases:
            with self.subTest(expression=source[:60]):
                result = compile_expression(source, self.programs)
                self.assertEqual(result.evaluate(evaluator), (expected,))

    def test_python_evaluation(self):
        self.check_evaluator(PythonEvaluator())

    def test_gmp_evaluation(self):
        native = native_engine()
        if native is None:
            self.skipTest("build the local C++/GMP engine or set D0_CPP_EXE")
        self.check_evaluator(GmpEvaluator(native))


class ScriptPreflightTests(unittest.TestCase):
    definitions = '''program $put(x,y) { 0=[r] (x||r) (y||r) }
program $branch(x) { 0=[r] 1=[t] [t (x||r)] }
'''

    def test_width_integer_and_aggregate_rejections_match_the_late_check(self):
        cases = (("$put(2,3)", "_MAX_WIDTH", 2),
                 ("$put(256,0)", "_DEFAULT_STATE_BITS", 1024),
                 ("$put(128,16)", "_DEFAULT_STATE_BITS", 12),
                 ("256", "_DEFAULT_STATE_BITS", 1024))
        for build in (lambda: PythonEvaluator(max_bits=8, isolated=False),
                      lambda: GmpEvaluator("unused", max_bits=8)):
            engine = build()
            for text, bound, cap in cases:
                source = self.definitions + text
                with self.subTest(adapter=type(engine), text=text), patch(f'compiler.backends.{bound}', cap):
                    with (patch.object(engine, "_check_compiled_input", None),
                          self.assertRaises(EvaluationError) as late):
                        next(run_script(source, engine, optimize=False))
                    iterator = run_script(source, engine, optimize=False)
                    with (patch("compiler.programs.encode", side_effect=AssertionError("unexpected encode")),
                          self.assertRaises(EvaluationError) as early):
                        next(iterator)
                    self.assertEqual(str(early.exception), str(late.exception))
                    self.assertEqual((early.exception.source_name, early.exception.line, early.exception.column),
                                     ("<stdin>", 3, 1))

    def test_exact_budget_and_reused_result_coordinates_use_the_same_state(self):
        engine = PythonEvaluator(max_bits=8, isolated=False)
        source = self.definitions + "$put(32,16)\n$x=3\n$put($branch($x),7)"
        with patch("compiler.backends._DEFAULT_STATE_BITS", 12):
            self.assertEqual(list(run_script(source, engine, optimize=False)), [(48,), (10,)])

    def test_optimized_preflight_checks_the_retained_input_only(self):
        source = self.definitions + "program $discard(x) {0=[r] (x) (r)}\n$discard(256)"
        engine = PythonEvaluator(max_bits=8, isolated=False)
        self.assertEqual(list(run_script(source, engine)), [(0,)])
        self.assertEqual(list(run_script(self.definitions + "$put(4,7)", engine)), [(11,)])
        literal = run_script(self.definitions + "256", engine)
        with (patch("compiler.expressions.make_program", side_effect=AssertionError("unexpected program")),
              self.assertRaises(EvaluationError)):
            next(literal)

    def test_unoptimized_preflight_rejects_before_remapping_instructions(self):
        engine = PythonEvaluator(max_bits=8, isolated=False)
        for source in ("$put(256,0)", "$put($branch(256),0)"):
            iterator = run_script(self.definitions + source, engine, optimize=False)
            with (patch("compiler.expressions.remap_tree", side_effect=AssertionError("unexpected lowering")),
                  self.assertRaises(EvaluationError)):
                next(iterator)

    def test_optimized_rejection_keeps_the_emitted_prefix_and_source(self):
        engine = PythonEvaluator(max_bits=8, isolated=False)
        source = self.definitions + "7\n256\n"
        iterator = run_script(source, engine)
        self.assertEqual(next(iterator), (7,))
        with self.assertRaises(EvaluationError) as rejected:
            next(iterator)
        self.assertEqual((rejected.exception.line, rejected.exception.column), (4, 1))

    def test_scripts_reuse_the_pid_without_materializing_a_canonical_tree(self):
        expression = "$branch($branch(1))"
        source = self.definitions + expression
        programs = compile_programs(self.definitions)
        for optimize in (False, True):
            with self.subTest(optimize=optimize), instruction_budget(4):
                program = compile_expression(expression, programs, optimize=optimize)
                self.assertEqual(program.tree, decode(program.pid))
                engine = PythonEvaluator(isolated=False)
                iterator = run_script(source, engine, optimize=optimize)
                with (patch("compiler.programs.decode", side_effect=AssertionError("decoded final tree")),
                      patch("compiler.programs.remap_tree", side_effect=AssertionError("copied final tree")),
                      patch.object(engine, "apply", wraps=engine.apply) as apply):
                    self.assertEqual(list(iterator), [(1,)])
                apply.assert_called_once_with(program.pid, program.initial_values())

    def test_unoptimized_pid_quota_is_checked_before_program_construction(self):
        expression = "$branch($branch(1))"
        source = self.definitions + expression
        engine = PythonEvaluator(max_bits=1, isolated=False)
        bits = compile_expression(expression, compile_programs(self.definitions), optimize=False).pid.bit_length()
        with patch("compiler.backends._DEFAULT_METADATA_BITS", bits):
            self.assertEqual(list(run_script(source, engine, optimize=False)), [(1,)])
        with patch("compiler.backends._DEFAULT_METADATA_BITS", bits-1):
            with (patch.object(engine, "_check_compiled_input", None),
                  self.assertRaises(EvaluationError) as late):
                next(run_script(source, engine, optimize=False))
            iterator = run_script(source, engine, optimize=False)
            with (patch("compiler.expressions.make_program", side_effect=AssertionError("constructed program")),
                  self.assertRaises(EvaluationError) as early):
                next(iterator)
            self.assertEqual(str(early.exception), str(late.exception))
            self.assertEqual((early.exception.line, early.exception.column), (3, 1))

    def test_optimized_codec_budget_still_precedes_input_rejection(self):
        engine = PythonEvaluator(max_bits=8, isolated=False)
        source = "256"
        with instruction_budget(0):
            with (patch.object(engine, "_check_compiled_input", None),
                  self.assertRaises(CompileError) as late):
                next(run_script(source, engine))
            with self.assertRaises(CompileError) as early:
                next(run_script(source, engine))
        self.assertEqual(str(early.exception), str(late.exception))
        self.assertIn("instruction limit exceeded", str(early.exception))

    def test_active_codec_instruction_budget_keeps_its_own_error_priority(self):
        engine = PythonEvaluator(max_bits=1, isolated=False)
        with instruction_budget(3):
            source = self.definitions + "$branch($branch(7))"
            with (patch.object(engine, "_check_compiled_input", None),
                  self.assertRaises(CompileError) as late):
                next(run_script(source, engine, optimize=False))
            iterator = run_script(source, engine, optimize=False)
            with (patch("compiler.programs.encode", side_effect=AssertionError("unexpected encode")),
                  self.assertRaises(CompileError) as early):
                next(iterator)
        self.assertEqual(str(early.exception), str(late.exception))
        self.assertIn("instruction limit exceeded", str(early.exception))

    def test_analysis_cache_keeps_its_existing_instruction_budget_behavior(self):
        engine = PythonEvaluator(max_instructions=4, isolated=False)
        source = self.definitions + "$branch($branch(7))"
        self.assertEqual(list(run_script(source, engine, optimize=False)), [(7,)])
        engine.max_instructions = 1
        self.assertEqual(list(run_script(source, engine, optimize=False)), [(7,)])

    def test_expansion_budget_precedes_lowering_and_preserves_an_emitted_prefix(self):
        source = 'program $branch(x) { 0=[r] 1=[t] [t (x||r)] }\n5\n$branch($branch(7))'
        bounded = PythonEvaluator(max_instructions=3, isolated=False)
        trusted = PythonEvaluator(max_instructions=None, max_bits=None, isolated=False)
        with patch("compiler.script.DEFAULT_MAX_INSTRUCTIONS", 3):
            for optimize in (False, True):
                with self.subTest(optimize=optimize):
                    output = run_script(source, bounded, optimize=optimize)
                    self.assertEqual(next(output), (5,))
                    with (patch("compiler.expressions.remap_tree", side_effect=AssertionError("lowered")),
                          self.assertRaisesRegex(CompileError, "preparation instruction limit") as failed):
                        next(output)
                    self.assertEqual((failed.exception.source_name, failed.exception.line, failed.exception.column),
                                     ("<stdin>", 3, 1))
                    self.assertEqual(list(run_script(source, trusted, optimize=optimize)), [(5,), (7,)])

    def test_definition_budget_checks_calls_before_encoding(self):
        bounded = PythonEvaluator(max_instructions=2, isolated=False)
        with patch("compiler.script.DEFAULT_MAX_INSTRUCTIONS", 2):
            run_script("program $f() { [t (x)] }", bounded)
            with (patch("compiler.programs.encode", side_effect=AssertionError("encoded")),
                  self.assertRaisesRegex(CompileError, "preparation instruction limit") as failed):
                run_script("program $f() {\n[t (x)]\n(y) }", bounded)
        self.assertEqual((failed.exception.source_name, failed.exception.line, failed.exception.column),
                         ("<stdin>", 3, 1))


class _CompilerProcess:
    def run_cli(self, *args, source=None):
        return subprocess.run(
            (sys.executable, "-B", "-X", "utf8", "-m", "compiler", *map(str, args)),
            cwd=ROOT,
            input=source, capture_output=True, encoding="utf-8", timeout=20,
        )


class CompilerCliTests(_CompilerProcess, unittest.TestCase):
    def test_script_character_limit_uses_decoded_file_and_stdin_characters(self):
        from compiler import __main__ as cli

        class ShortReader(StringIO):
            def read(self, size=-1):
                if size < 0:
                    raise AssertionError("unbounded read of bounded stdin")
                return super().read(min(size, 2))

        source = "#é🙂\n7"
        engine = PythonEvaluator(max_instructions=1, isolated=False)
        with (tempfile.TemporaryDirectory() as directory,
              patch("compiler.script.DEFAULT_MAX_INSTRUCTIONS", 1),
              patch("compiler.script._SOURCE_CHARS_PER_STATEMENT", len(source)),
              patch.object(cli, "_evaluator", return_value=engine)):
            path = Path(directory, "entrée.xd")
            path.write_text(source, encoding="utf-8-sig")
            for file in ("-", str(path)):
                args = cli._interpreter_parser().parse_args([file])
                with (self.subTest(file=file), patch("sys.stdin", ShortReader("\ufeff"+source)),
                      redirect_stdout(StringIO()) as output):
                    cli._run_script(args)
                    self.assertEqual(output.getvalue(), "7\n")
            extra = source+" #comment"
            path.write_text(extra, encoding="utf-8-sig")
            for file in ("-", str(path)):
                args = cli._interpreter_parser().parse_args([file])
                stream = ShortReader("\ufeff"+extra)
                with self.subTest(file=file):
                    with (patch("sys.stdin", stream),
                          patch("compiler.script.run_script", side_effect=AssertionError("root was not bounded")),
                          self.assertRaisesRegex(CompileError, "source character limit") as failed):
                        cli._run_script(args)
                    self.assertEqual((failed.exception.source_name, failed.exception.line, failed.exception.column),
                                     ("<stdin>" if file == "-" else str(path.resolve()), 1, 1))
                    if file == "-":
                        self.assertEqual(stream.tell(), len(source)+2)
            trusted = PythonEvaluator(max_instructions=None, max_bits=None, isolated=False)
            with (patch.object(cli, "_evaluator", return_value=trusted), patch("sys.stdin", StringIO("\ufeff"+extra)),
                  redirect_stdout(StringIO()) as output):
                cli._run_script(cli._interpreter_parser().parse_args(["-", "--unbounded"]))
                self.assertEqual(output.getvalue(), "7\n")

    def test_cli_roundtrip_and_generated_program(self):
        build = ROOT / "build"
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=build, prefix="pid-compiler-") as directory:
            tree_path = Path(directory) / "tree.txt"
            program_path = Path(directory) / "programs.txt"
            printed = self.run_cli("tree", "decompile", "5633207")
            self.assertEqual(printed.returncode, 0, printed.stderr)
            tree_path.write_text(printed.stdout, encoding="utf-8")
            tree = self.run_cli("tree", "compile", tree_path)
            self.assertEqual(tree.returncode, 0, tree.stderr)
            self.assertEqual(tree.stdout.strip(), "5633207")
            formatted = self.run_cli("tree", "format", tree_path)
            self.assertEqual(formatted.returncode, 0, formatted.stderr)
            self.assertEqual(formatted.stdout, printed.stdout)

            program_path.write_text(EXPRESSIONS, encoding="utf-8")
            pretty_programs = self.run_cli("program", "format", program_path)
            self.assertEqual(pretty_programs.returncode, 0, pretty_programs.stderr)
            self.assertEqual(compile_programs(pretty_programs.stdout), compile_programs(EXPRESSIONS))
            artifact = self.run_cli("expr", "compile", program_path, "$add($dup(7).1,9)", "--no-optimize")
            self.assertEqual(artifact.returncode, 0, artifact.stderr)
            self.assertEqual(json.loads(artifact.stdout), {
                "format": "pid-program-v1", "codec": "pid-tree-v1", "name": "$result",
                "pid": "2597795", "width": 5, "parameters": [],
                "constants": [[0, "7"], [4, "9"]], "outputs": [3],
            })
            generated = self.run_cli("expr", "compile", program_path, "$add($dup(7).1,9)",
                                     "--no-optimize", "--text")
            self.assertEqual(generated.returncode, 0, generated.stderr)
            program_path.write_text(generated.stdout, encoding="utf-8")
            recompiled = self.run_cli("program", "compile", program_path)
            self.assertEqual(recompiled.returncode, 0, recompiled.stderr)
            self.assertEqual(json.loads(recompiled.stdout), json.loads(artifact.stdout))
            evaluated = self.run_cli("expr", "run", program_path, "$result()")
            self.assertEqual(evaluated.returncode, 0, evaluated.stderr)
            self.assertEqual(json.loads(evaluated.stdout), ["16"])

            tree_path.write_text("(a|a)", encoding="utf-8")
            invalid = self.run_cli("tree", "compile", tree_path)
            self.assertNotEqual(invalid.returncode, 0)
            self.assertEqual(invalid.stdout, "")
            self.assertIn("1:4", invalid.stderr)
            self.assertNotIn("Traceback", invalid.stderr)

    def test_cli_standalone_literal(self):
        result = self.run_cli("expr", "run", "0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), ["0"])

    def test_cli_unbounded_for_all_evaluation_modes(self):
        source = "program $move(x) { 0=[y] (x||y) }\n"
        invocations = (
            (("-", "--unbounded"), source + "$move(7)\n", "7"),
            (("program", "run", "-", "$move", "7", "--unbounded"), source, '["7"]'),
            (("expr", "run", "-", "$move(7)", "--unbounded"), source, '["7"]'),
        )
        native = native_engine()
        backends = ((), ("--gmp", native)) if native else ((),)
        for options in backends:
            for args, text, expected in invocations:
                with self.subTest(args=args, options=options):
                    result = self.run_cli(*args, *options, source=text)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), expected)

    def check_script(self, suffix, *options):
        build = ROOT / "build"
        build.mkdir(exist_ok=True)
        source = EXPRESSIONS + """\
$saved = $difference(12,5)
$saved
$saved.1
$saved.2
$duplicate = $dup(9).1
$duplicate.0
$add(
    $saved.2,
    $duplicate
)
$tick(4,99)
$saved = $add($saved,$duplicate)
$saved
$dup(0)
0 0007
""" + "9"*150 + "\n"
        with tempfile.TemporaryDirectory(dir=build, prefix="pid compiler examples ") as directory:
            definitions = Path(directory) / f"examples.{suffix}"
            definitions.write_text(source, encoding="utf-8")
            result = self.run_cli(definitions, *options)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
            self.assertEqual(result.stdout.splitlines(),
                             ["7", "0", "5", "9", "14", "4 99 4", "16", "0 0", "0", "7", "9"*150])

    def test_cli_script_python(self):
        self.check_script("txt")
        self.check_script("XD", "--no-optimize")

    def test_cli_script_gmp(self):
        native = native_engine()
        if native is None:
            self.skipTest("build the local C++/GMP engine or set D0_CPP_EXE")
        self.check_script("XD", "--gmp", native)

    def test_cli_stdin_distinguishes_external_names_and_decimal_literals(self):
        source = """\
program $9($) { 0=[$] (z|$) }
$_ = 001
$$ = $9($_)
$9($$)
09 $$
"""
        result = self.run_cli("-", source=source)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["1", "9", "1"])

    def test_cli_accepts_utf8_bom_from_stdin(self):
        for args, source, output in (
            (("-",), "7\n", "7"),
            (("tree", "compile", "-"), "(x)\n", "1"),
            (("expr", "run", "-", "$dup(7).1"), EXPRESSIONS, '["7"]'),
        ):
            with self.subTest(args=args):
                result = self.run_cli(*args, source="\ufeff" + source)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), output)

    def test_cli_expressions_must_be_in_file(self):
        result = self.run_cli("-", "$dup(5)", source=EXPRESSIONS)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Traceback", result.stderr)

    def test_cli_script_errors_stop_at_the_first_bad_statement(self):
        definitions = "program $dup(x) { 0=[a,b] (x||a,b) }\n"
        invalid_statements = (
            ("$dup(2).9", "output"),
            ("$dup(2)$dup(3)", "whitespace"),
            ("$missing", "$missing"),
            ("$future = $future", "$future"),
            ("$dup = 7", "$dup"),
            ("$new = 8\n$new.1", "output"),
            ("$new = 8\n$new(1)", "$new"),
            ("$dup", "parentheses"),
            ("$ = 9", "$"),
            ("dup(2)", "starting with '$'"),
        )
        for invalid, diagnostic in invalid_statements:
            with self.subTest(invalid=invalid):
                result = self.run_cli("-", source=definitions + "$dup(5).1\n" + invalid + "\n$dup(3)\n")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(diagnostic, result.stderr)
                self.assertRegex(result.stderr, r"\b[34]:\d+\b")
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(result.stdout, "")


class CompilerImportTests(_CompilerProcess, unittest.TestCase):
    def setUp(self):
        build = ROOT / "build"
        build.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=build, prefix="compiler-imports-")
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def write(self, name, source):
        path = self.directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        return path

    def assert_compile_failure(self, result, *diagnostics):
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Traceback", result.stderr)
        for diagnostic in diagnostics:
            self.assertIn(diagnostic, result.stderr)

    def check_import_order(self, *options):
        self.write("project/lib/sub/leaf.xd", """\
40
program $leaf(x) { 0=[y] (x||y) }
$leaf(41)
""")
        self.write("project/lib/library #1.xd", """\
$value = 20
$value
import "sub/leaf.xd"
program $local(x) { 0=[y] (x||y) }
$local($leaf(21))
""")
        main = self.write("project/main.xd", """\
# import "missing.xd"
$value = 10
$value
import "lib/library #1.xd" # '#' is part of the quoted path only
$value
program $later(x) {
    0=[y] # result
    (x||y)
}
$later($local($leaf(60)))
""")
        result = self.run_cli(main, *options)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout.splitlines(), ["10", "20", "40", "41", "21", "10", "60"])

    def test_nested_import_execution_order_python(self):
        self.check_import_order()

    def test_nested_import_execution_order_gmp(self):
        native = native_engine()
        if native is None:
            self.skipTest("build the local C++/GMP engine or set D0_CPP_EXE")
        self.check_import_order("--gmp", native)

    def test_unknown_program_before_definition_or_import(self):
        self.write("library.xd", "program $f(x) {0=[x] (z|x)}\n")
        for later in ('import "library.xd"', "program $f(x) {0=[x] (z|x)}"):
            with self.subTest(later=later):
                main = self.write("main.xd", f"1\n$f(2)\n{later}\n")
                self.assert_compile_failure(self.run_cli(main), "main.xd:2:", "$f")

    def test_globals_do_not_cross_import_boundaries(self):
        child = "lib/library.xd"
        self.write(child, "$secret = 20\n")
        main = self.write("main.xd", f'10\nimport "{child}"\n$secret\n')
        self.assert_compile_failure(self.run_cli(main), "main.xd:3:", "$secret")
        self.write(child, "20\n$secret\n")
        self.write("main.xd", f'$secret = 10\n1\nimport "{child}"\n')
        self.assert_compile_failure(self.run_cli(main), "library.xd:2:", "$secret")

    def test_programs_defined_by_the_importer_are_not_visible_in_the_child(self):
        self.write("lib/library.xd", "20\n$parent(21)\n")
        main = self.write("main.xd", 'program $parent(x) {0=[x] (z|x)}\n1\nimport "lib/library.xd"\n')
        self.assert_compile_failure(self.run_cli(main), "library.xd:2:", "$parent")

    def test_program_names_conflict_with_preexisting_globals_in_the_same_scope(self):
        self.write("library.xd", "program $f(x) {0=[x] (z|x)}\n")
        for later in ('import "library.xd"', "program $f(x) {0=[x] (z|x)}"):
            with self.subTest(later=later):
                main = self.write("main.xd", f"$f = 2\n$f\n{later}\n")
                self.assert_compile_failure(self.run_cli(main), "main.xd:3:", "$f")

    def test_duplicate_program_reports_both_definitions_before_any_output(self):
        self.write("lib/library.xd", "11\nprogram $f(x) {0=[x] (z|x)}\n")
        main = self.write("main.xd", 'program $f(x) {0=[x] (z|x)}\n7\nimport "lib/library.xd"\n')
        self.assert_compile_failure(self.run_cli(main), "main.xd:1:", "library.xd:2:", "$f")
        self.write("main.xd", 'import "lib/library.xd"\n7\nprogram $f(x) {0=[x] (z|x)}\n')
        self.assert_compile_failure(self.run_cli(main), "main.xd:3:", "library.xd:2:", "$f")
        self.write("main.xd", "program $f(x) {0=[x] (z|x)}\n7\nprogram $f(x) {0=[x] (z|x)}\n")
        self.assert_compile_failure(self.run_cli(main), "main.xd:1:", "main.xd:3:", "$f")
        self.write("second.xd", "13\nprogram $f(x) {0=[x] (z|x)}\n")
        self.write("main.xd", 'import "lib/library.xd"\nimport "second.xd"\n')
        self.assert_compile_failure(self.run_cli(main), "library.xd:2:", "second.xd:2:", "$f")

    def test_late_syntax_error_in_import_prevents_any_output(self):
        self.write("lib/broken.xd", "23\nprogram $bad(x) { (x||x) }\n")
        main = self.write("main.xd", '17\nimport "lib/broken.xd"\n')
        self.assert_compile_failure(self.run_cli(main), "broken.xd:2:")
        native = native_engine()
        if native is not None:
            self.assert_compile_failure(self.run_cli(main, "--gmp", native), "broken.xd:2:")

    def test_imports_are_relative_to_each_file_and_cannot_use_parent_segments(self):
        outside = self.write("project/above.xd", "999\n")
        self.write("project/lib/grandchild/local.xd", "1\n")
        main = self.write("project/main.xd", '17\nimport "lib/library.xd"\n')
        for path in ("../above.xd", "grandchild/../../above.xd",
                     "grandchild/../grandchild/local.xd", outside.as_posix(),
                     "C:above.xd", r"\above.xd", r"..\above.xd"):
            with self.subTest(path=path):
                self.write("project/lib/library.xd", f'19\nimport "{path}"\n')
                self.assert_compile_failure(self.run_cli(main), "library.xd:2:", "import")

    def test_import_requires_a_quoted_file_at_script_level(self):
        self.write("project/lib/valid.xd", "21\n")
        for statement in ('import lib/valid.xd', 'import "lib/missing.xd"', 'import "lib"',
                          'program $f(x) { import "lib/valid.xd" (x) }'):
            with self.subTest(statement=statement):
                main = self.write("project/main.xd", f"17\n{statement}\n")
                self.assert_compile_failure(self.run_cli(main), "main.xd:2:")

    def test_imports_use_windows_filename_rules_on_every_platform(self):
        for name in ("cOn.txt", "NUL .xd", "CONOUT$.xd", "COM¹.xd", "lpt9.xd", "aux/script.xd",
                     "file.", "file ", "file?", "x:stream"):
            with self.subTest(name=name):
                main = self.write("main.xd", f'17\nimport "lib/{name}"\n')
                self.assert_compile_failure(self.run_cli(main), "main.xd:2:", "invalid import file path")
        for name in ("com0.xd", "lpt10.xd", "a# b.xd", ".hidden"):
            self.write(f"lib/{name}", "23\n")
        main = self.write("main.xd", 'import "lib/com0.xd"\nimport "./lib//lpt10.xd"\n'
                          'import "lib/a# b.xd"\nimport "lib/.hidden"\n')
        result = self.run_cli(main)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["23"] * 4)

    def test_import_link_cannot_point_outside_the_importer_directory(self):
        outside = self.write("outside/hidden.xd", "999\n")
        if os.name == "nt":
            main = self.write("project/main.xd", '17\nimport "link/hidden.xd"\n')
            link = main.parent / "link"
            junction = subprocess.run(
                ("powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                 "New-Item -ItemType Junction -Path $env:COMPILER_TEST_JUNCTION -Target $env:COMPILER_TEST_TARGET"),
                env={**os.environ, "COMPILER_TEST_JUNCTION": str(link),
                     "COMPILER_TEST_TARGET": str(outside.parent)},
                capture_output=True, encoding="utf-8", timeout=20,
            )
            self.assertEqual(junction.returncode, 0, junction.stderr)
            self.addCleanup(link.rmdir)
            target = link / "hidden.xd"
        else:
            main = self.write("project/main.xd", '17\nimport "link.xd"\n')
            target = main.parent / "link.xd"
            target.symlink_to(outside)
        self.assertEqual(target.resolve(strict=True), outside.resolve(strict=True))
        self.assert_compile_failure(
            self.run_cli(main), "main.xd:2:", "import path leaves the importing file's directory through a link")

    def test_import_cycle(self):
        main = self.write("main.xd", '17\nimport "library.xd"\n')
        self.write("library.xd", '19\nimport "main.xd"\n')
        self.assert_compile_failure(self.run_cli(main), "main.xd", "library.xd", "cycle")

    def test_repeated_imports_without_exports_still_print_in_distinct_scopes(self):
        child = self.write("value.xd", "$v = 9\n$v\n")
        source = '7\nimport "value.xd"\nimport "value.xd"\n'
        main = self.write("main.xd", source)
        engine = PythonEvaluator(max_instructions=6, isolated=False)
        with patch("compiler.script.DEFAULT_MAX_INSTRUCTIONS", 6):
            with self.assertRaisesRegex(CompileError, "expanded script statement limit") as failed:
                run_script(source, engine, path=main)
            self.assertEqual((failed.exception.source_name, failed.exception.line), (str(child), 2))
            engine.max_instructions = 7
            self.assertEqual(list(run_script(source, engine, path=main)), [(7,), (9,), (9,)])

    def test_cached_exports_traverse_names_once_in_a_scope(self):
        from compiler import script

        visited = []

        class CountNames(dict):
            def __iter__(self):
                for name in super().__iter__():
                    visited.append(name)
                    yield name

        def tracked_source(*args):
            frame = original(*args)
            frame.programs = CountNames()
            return frame

        original = script._Source
        names = [f"$f{i}" for i in range(8)]
        self.write("lib.xd", "\n".join(f"program {name}(x) {{ 0=[y] (x||y) }}" for name in names))
        self.write("wrap.xd", 'import "lib.xd"\n')
        source = '$v = 3\nprogram $own(x) { (x) }\n' + 'import "wrap.xd"\n'*8 + '$f0($v)\n'
        main = self.write("main.xd", source)
        with patch.object(script, "_Source", tracked_source):
            self.assertEqual(list(run_script(source, PythonEvaluator(isolated=False), path=main)), [(3,)])
        self.assertLessEqual(len(visited), len(names))

    def test_reexports_keep_later_definitions_private_to_the_wrapper(self):
        self.write("lib.xd", "program $base(x) { (x) }")
        definition = "program $extra(x) { (x) }"
        self.write("extra.xd", definition)
        other = self.write("other.xd", 'import "lib.xd"\n$extra(1)')
        source = 'import "first.xd"\nimport "other.xd"'
        main = self.write("main.xd", source)
        for extra in (definition, 'import "extra.xd"'):
            self.write("first.xd", 'import "lib.xd"\n'+extra)
            with self.subTest(extra=extra):
                with self.assertRaisesRegex(CompileError, "unknown") as failed:
                    run_script(source, PythonEvaluator(isolated=False), path=main)
                self.assertEqual((failed.exception.source_name, failed.exception.line), (str(other), 2))

    def test_ambient_codec_limit_locates_the_definition_and_preserves_its_type(self):
        definition = "\n  program $f() { (x) (y) }"
        child = self.write("lib.xd", definition)
        source = '7\nimport "lib.xd"'
        main = self.write("main.xd", source)
        with instruction_budget(1):
            with self.assertRaises(CompileError) as failed:
                run_script(source, PythonEvaluator(isolated=False), path=main)
            with self.assertRaises(InstructionLimitError) as direct:
                compile_programs(definition, source_name=str(child))
            with self.assertRaisesRegex(CompileError, "does not appear in the tree"):
                compile_programs(definition.replace("$f()", "$f(missing)"), source_name=str(child))
        for error in (failed.exception, direct.exception):
            self.assertEqual((error.source_name, error.line, error.column), (str(child), 2, 3))
            self.assertIsInstance(error.__cause__, InstructionLimitError)
        self.assertEqual(compile_programs(definition)["$f"].tree, decode(compile_program(definition).pid))

    def test_import_character_budget_counts_each_read_before_parsing(self):
        self.write("value.xd", "#" * 39 + "\n9\n")
        source = 'import "value.xd"\nimport "value.xd"\n'
        main = self.write("main.xd", source)
        engine = PythonEvaluator(max_instructions=5, isolated=False)
        with (patch("compiler.script.DEFAULT_MAX_INSTRUCTIONS", 5),
              patch("compiler.script._SOURCE_CHARS_PER_STATEMENT", 20),
              self.assertRaisesRegex(CompileError, "expanded script source character limit") as failed):
            run_script(source, engine, path=main)
        self.assertEqual((failed.exception.source_name, failed.exception.line, failed.exception.column),
                         (str(main), 2, 8))

    def check_import_diamond(self, *options):
        self.write("lib/base.xd", """\
$value = 40
$value
program $copy(x) { 0=[y] (x||y) }
""")
        self.write("lib/left.xd", """\
$value = 21
import "base.xd"
$copy($value)
""")
        self.write("lib/right.xd", """\
$value = 22
import "./base.xd"
$copy($value)
""")
        main = self.write("main.xd", r"""
$value = 60
import "lib/left.xd"
import "lib\right.xd"
import "lib//./left.xd"
import "lib/base.xd"
$copy($value)
""")
        for _ in range(2):
            result = self.run_cli(main, *options)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), ["40", "21", "22", "60"])

    def test_reexports_are_shared_across_import_paths_python(self):
        self.check_import_diamond()

    def test_reexports_are_shared_across_import_paths_gmp(self):
        native = native_engine()
        if native is None:
            self.skipTest("build the local C++/GMP engine or set D0_CPP_EXE")
        self.check_import_diamond("--gmp", native)

    def test_library_is_loaded_again_for_a_new_script_execution(self):
        source = 'import "library.xd"\nimport "./library.xd"\n'
        main = self.write("main.xd", source)
        evaluator = PythonEvaluator()
        for value in (19, 27):
            self.write("library.xd", f"{value}\nprogram $f(x) {{ 0=[y] (x||y) }}\n")
            self.assertEqual(list(run_script(source, evaluator, path=main)), [(value,)])

    def test_cached_exports_still_conflict_with_the_importers_globals(self):
        self.write("lib/base.xd", "program $f(x) { 0=[y] (x||y) }\n")
        self.write("lib/wrapper.xd", 'import "base.xd"\n')
        self.write("lib/conflict.xd", '$f = 5\nimport "./wrapper.xd"\n')
        main = self.write("main.xd", 'import "lib/wrapper.xd"\nimport "lib/conflict.xd"\n')
        self.assert_compile_failure(self.run_cli(main), "conflict.xd:2:", "conflicts with a global", "$f")

    def test_expression_only_import_is_executed_each_time(self):
        self.write("library.xd", "$value = 4\n$value\n")
        main = self.write("main.xd", 'import "library.xd"\n10\nimport "library.xd"\n')
        result = self.run_cli(main)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["4", "10", "4"])

    def test_stdin_import_requires_a_file_location(self):
        self.assert_compile_failure(self.run_cli("-", source='17\nimport "library.xd"\n'), "import")

    def test_validation_precedes_any_evaluation(self):
        class NoEvaluation:
            def apply(self, pid, values):
                raise AssertionError("validation must finish before calling the evaluator")

        source = "17\n$x = 3\n$x.1\n"
        with self.assertRaises(CompileError) as caught:
            next(run_script(source, NoEvaluation()))
        self.assertEqual(caught.exception.line, 3)

    def test_backend_failure_preserves_exception_cause_and_import_location(self):
        error = WorkerMemoryError("backend failure")
        cause = OSError("worker failure")

        class FailingEvaluator:
            def apply(self, pid, values):
                if values[0] == 13:
                    raise error from cause
                return values

        library = self.write("library.xd", "# preserve the statement coordinates\n  13\n")
        source = '7\nimport "library.xd"\n17\n'
        main = self.write("main.xd", source)
        results = run_script(source, FailingEvaluator(), path=main)
        self.assertEqual(next(results), (7,))
        with self.assertRaises(WorkerMemoryError) as caught:
            next(results)
        self.assertIs(caught.exception, error)
        self.assertIs(error.__cause__, cause)
        self.assertEqual((error.source_name, error.line, error.column), (str(library), 2, 3))
        self.assertEqual(str(error), f"{library}:2:3: backend failure")
        self.assertEqual(list(results), [])

    def test_missing_gmp_is_an_evaluation_error(self):
        missing = self.directory / "missing-engine.exe"
        with self.assertRaises(EvaluationError) as caught:
            next(run_script("1\n", GmpEvaluator(missing)))
        self.assertIsInstance(caught.exception.__cause__, OSError)
        self.assertIn("<stdin>:1:1:", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
