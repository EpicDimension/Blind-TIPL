"""Reproduce the compiler optimizer differential against a literal interpreter.

Discovery runs the fast profile. Run this file with --mode long to enlarge the
corpus. D0_CPP_EXE selects the native GMP driver for --require-native.
"""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import argparse
from contextlib import nullcontext
from dataclasses import dataclass
from random import Random
import unittest

from compiler import compile_expression, compile_programs
from compiler.backends import GmpEvaluator, PythonEvaluator
from native_test_paths import native_executable
from pid import Call, decode


SEEDS = (0x852CEE, 0xB63420, 0xF559DB, 0x1D135B, 0x790AC4)
PROFILES = {"fast": (2, 2, 24), "long": (len(SEEDS), 8, 120)}
GLOBALS = {"$state": (0, 1, 7, (1 << 96) + 25), "$backup": (2, 0, 2)}


def native_path():
    path = native_executable("d0", variable="D0_CPP_EXE")
    return path if path.is_file() else None


def literal_pass(body, initial):
    """Execute the original instructions directly, with bounded test clocks."""
    state = list(initial)
    remaining = 100_000

    def execute(rows):
        nonlocal remaining
        for instruction in rows:
            remaining -= 1
            if remaining < 0:
                raise AssertionError("literal fixture exceeded its work budget")
            if isinstance(instruction, Call):
                (timer,), guards, targets = instruction.header
                elapsed = 0
                while state[timer] > elapsed and all(state[v] for v in guards):
                    execute(instruction.body)
                    elapsed += 1
                state[timer] -= elapsed
                for v in targets:
                    state[v] += elapsed
                continue
            sources, guards, targets = instruction
            if all(state[v] for v in guards):
                amount = min(state[v] for v in sources)
                for v in sources:
                    state[v] -= amount
                for v in targets:
                    state[v] += amount

    execute(body)
    return tuple(state)


def role_text(row):
    roles = [",".join(f"v{v}" for v in role) for role in row]
    return "|".join(roles).rstrip("|")


def body_text(body):
    return " ".join(f"[{role_text(row.header)} {body_text(row.body)}]"
                    if isinstance(row, Call) else f"({role_text(row)})"
                    for row in body)


@dataclass(frozen=True)
class Definition:
    name: str
    width: int
    parameters: tuple
    constants: tuple
    outputs: tuple
    timers: frozenset
    body: tuple

    def text(self):
        params = ",".join(f"v{v}" for v in self.parameters)
        outputs = ",".join(f"v{v}" for v in self.outputs)
        seeds = " ".join(f"{value}=[v{coordinate}]" for coordinate, value in self.constants)
        return f"program {self.name}({params}) {{0=[{outputs}] {seeds} {body_text(self.body)}}}"

    def compose(self, arguments):
        state = [0] * self.width
        for v, value in (*self.constants, *zip(self.parameters, arguments)):
            state[v] = value
        final = literal_pass(self.body, state)
        return tuple(final[v] for v in self.outputs)


def generated_program(rng, index):
    width = rng.randrange(4, 8)
    payload = tuple(range(width))
    clocks = set()

    def ordinary(available):
        width = len(available)
        variables = rng.sample(available, width)
        sources = rng.randrange(1, 3)
        guard_end = sources + rng.randrange(min(2, width - sources) + 1)
        target_end = guard_end + rng.randrange(min(2, width - guard_end) + 1)
        return (tuple(variables[:sources]), tuple(variables[sources:guard_end]),
                tuple(variables[guard_end:target_end]))

    def body(depth, available):
        rows = [ordinary(available) for _ in range(rng.randrange(1, 6))]
        if depth:
            for _ in range(rng.randrange(1, 3)):
                timer = width + len(clocks)
                clocks.add(timer)
                guard, counter = rng.sample(available, 2)
                header = ((timer,), (guard,) if rng.randrange(3) else (),
                          (counter,) if rng.randrange(3) else ())
                child_available = tuple(v for v in available if v not in header[2])
                child = body(depth - 1 if rng.randrange(4) else 0, child_available)
                rows.insert(rng.randrange(len(rows) + 1), Call(header, child))
        return tuple(rows)

    rows = body(index % 3, payload)

    def coordinates(nodes):
        for node in nodes:
            row = node.header if isinstance(node, Call) else node
            for role in row:
                yield from role
            if isinstance(node, Call):
                yield from coordinates(node.body)

    eligible = sorted(set(coordinates(rows)))
    arity = rng.randrange(min(3, len(eligible)) + 1)
    params = tuple(rng.sample(eligible, arity))
    seeded = [v for v in eligible if v not in params]
    constants = tuple((v, rng.randrange(1, 6)) for v in seeded if rng.randrange(3) == 0)
    outputs = tuple(rng.choices(eligible, k=rng.randrange(1, 5)))
    return Definition(f"$f{index}", width + len(clocks), params, constants,
                      outputs, frozenset(clocks), rows)


DIRECTED = (
    Definition("$split", 4, (0,), (), (2, 1, 2, 3), frozenset(),
               (((0,), (), (1, 2)), ((3,), (2,), ()))),
    Definition("$guardTimer", 6, (0, 1, 2), ((5, 2),), (0, 4, 3, 4), frozenset({0, 5}),
               (Call(((0,), (1,), (3,)),
                     (Call(((5,), (1,), ()), (((1, 2), (), (4,)),)),
                      ((1,), (), (4,)))),)),
    Definition("$sameSink", 5, (0, 1, 2), (), (3, 1, 0), frozenset(),
               (((0,), (2,), (3,)), ((1,), (), (3,)), ((4,), (), ()))),
    Definition("$seed", 3, (), ((0, 5),), (0, 2, 0), frozenset(),
               (((1,), (0,), (2,)),)),
    Definition("$chain", 4, (0,), (), (3, 0), frozenset(),
               (((0,), (), (1,)), ((1,), (), (2,)), ((2,), (), (3,)))),
    Definition("$pair", 6, (0, 1, 2), ((3, 2),), (0, 4, 5), frozenset(),
               (((0, 1), (2, 3), (4, 5)), ((2,), (5,), (1,)))),
)

# These are built as expression trees, separately from the text parser.
@dataclass(frozen=True)
class Invoke:
    program: Definition
    arguments: tuple
    output: int | None

    def text(self):
        children = ",".join(text(value) for value in self.arguments)
        selector = "" if self.output is None else f".{self.output}"
        return f"{self.program.name}({children}){selector}"

    def compose(self, all_outputs=False):
        inputs = tuple(compose(x)[0] for x in self.arguments)
        outputs = self.program.compose(inputs)
        return outputs if all_outputs and self.output is None else (outputs[self.output or 0],)


@dataclass(frozen=True)
class Global:
    name: str
    output: int | None

    def text(self):
        selector = "" if self.output is None else f".{self.output}"
        return self.name + selector

    def compose(self, all_outputs=False):
        return (GLOBALS[self.name][self.output or 0],)


def text(expression):
    return str(expression) if isinstance(expression, int) else expression.text()


def compose(expression, all_outputs=False):
    return (expression,) if isinstance(expression, int) else expression.compose(all_outputs)


def generate_expression(rng, definitions, depth, *, root=False, all_outputs=False):
    if depth == 0 or not root and rng.randrange(3) == 0:
        if rng.randrange(3) == 0:
            name = rng.choice(tuple(GLOBALS))
            selector = rng.choice((None, *range(len(GLOBALS[name]))))
            return Global(name, selector)
        return rng.choice((0, 0, 1, 1, 2, 3, 7, rng.getrandbits(96)))
    p = rng.choice(definitions)
    arguments = []
    for v in p.parameters:
        argument = generate_expression(rng, definitions, depth - 1)
        if v in p.timers and compose(argument)[0] > 7:
            argument = rng.randrange(8)
        arguments.append(argument)
    selector = None if all_outputs or rng.randrange(3) == 0 else rng.randrange(len(p.outputs))
    return Invoke(p, tuple(arguments), selector)


def directed_expressions():
    split, guard, sink, seed, chain, pair = DIRECTED
    calls = (
        Invoke(sink, (Invoke(split, (7,), 1), Invoke(split, (2,), 0), 1), None),
        Invoke(guard, (5, 1, 3), None),
        Invoke(guard, (0, 1, 3), None),
        Invoke(guard, (5, 0, 3), 1),
        Invoke(guard, (1, 1, 3), None),
        Invoke(guard, (Invoke(seed, (), 2), Invoke(split, (5,), 1), 2), 0),
        Invoke(chain, (Invoke(sink, (9, 4, 1), 0),), None),
        Invoke(pair, (0, 0, 1), None),
        Invoke(pair, (4, 4, 3), None),
        Invoke(pair, (9, 4, 0), 2),
        Invoke(split, (Global("$state", 3),), None),
        Global("$backup", None), Global("$state", 3), 0, 1, (1 << 129) + 5,
    )
    return tuple((call, all_outputs) for call in calls for all_outputs in (False, True))


def corpus(profile):
    seeds, batches, cases = PROFILES[profile]
    source = "\n".join(p.text() for p in DIRECTED)
    yield "directed", source, directed_expressions()
    for seed in SEEDS[:seeds]:
        for batch in range(batches):
            rng = Random(seed ^ (batch << 32))
            programs = tuple(generated_program(rng, index) for index in range(9))
            definitions = "\n".join(p.text() for p in programs)
            # Give every generated definition a direct invocation as well.
            cases_in_batch = [
                (Invoke(program, tuple(rng.randrange(1, 7) for _ in program.parameters), None), True)
                for program in programs
            ]
            for i in range(cases):
                all_outputs = bool(i % 2)
                expr = generate_expression(rng, programs, 1 + i % 4,
                                           root=True, all_outputs=all_outputs)
                cases_in_batch.append((expr, all_outputs))
            yield f"{seed:#x}/{batch}", definitions, cases_in_batch


class CompilerDifferentialTests(unittest.TestCase):
    mode = "fast"
    report = False

    def compare(self, executable=None):
        total = reductions = 0
        engine = "Python" if executable is None else "GMP"
        for label, definitions, cases in corpus(self.mode):
            programs = compile_programs(definitions)
            evaluator = PythonEvaluator() if executable is None else GmpEvaluator(executable)
            session = nullcontext() if executable is None else evaluator.session()
            with session:
                for index, (expr, all_outputs) in enumerate(cases):
                    source = text(expr)
                    with self.subTest(engine=engine, batch=label, index=index,
                                      all_outputs=all_outputs, expression=source):
                        expected = compose(expr, all_outputs)
                        options = dict(globals=GLOBALS, all_outputs=all_outputs)
                        base = compile_expression(source, programs, optimize=False, **options)
                        compact = compile_expression(source, programs, optimize=True, **options)
                        self.assertLessEqual(compact.pid, base.pid,
                                             msg="optimizer increased the numeric PID")
                        reductions += compact.pid < base.pid
                        for artifact in (base, compact):
                            self.assertEqual(artifact.tree, decode(artifact.pid))
                            initial = artifact.initial_values()
                            literal = literal_pass(artifact.tree, initial)
                            self.assertEqual(tuple(literal[v] for v in artifact.outputs), expected)
                            self.assertEqual(evaluator.apply(artifact.pid, initial), literal)
                    total += 1
        self.assertGreater(reductions, 0)
        if self.report:
            print(f"{engine}: {total} expressions, {2 * total} states, "
                  f"{reductions} smaller PID ({100 * reductions / total:.1f}%)", flush=True)

    def test_python(self):
        self.compare()

    def test_gmp(self):
        executable = native_path()
        if executable is None:
            self.skipTest("compile the local GMP engine or set D0_CPP_EXE")
        self.compare(executable)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=PROFILES, default="fast")
    parser.add_argument("--require-native", action="store_true")
    args = parser.parse_args()
    if args.require_native and native_path() is None:
        parser.error("compile the local GMP engine or set D0_CPP_EXE")
    CompilerDifferentialTests.mode = args.mode
    CompilerDifferentialTests.report = True
    unittest.main(argv=[__file__], verbosity=2)


if __name__ == "__main__":
    main()
