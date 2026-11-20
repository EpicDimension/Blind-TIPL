"""Reproducible differential checks for the public Python and GMP PID solvers.

Run discovery for the fast corpus or this file with --mode long for more seeds.
D0_CPP_EXE selects the native --batch driver.
"""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import random
import subprocess
import tempfile
import unittest

from d0 import Pool
from native_test_paths import native_executable
from pid import Call, Limits, decode, encode
from test_c import bounds, tree_events
from test_d0_sqlite import Native
from test_hierarchy import (CHILD_GROUPS, NESTED_GUARD, REARM_NEXT_PASS,
                            RESTORED_CHILD_GUARD, literal_hierarchy, native_query,
                            shared_sinks_case)
from test_l0_total_regression import cases as flat_directed, random_cases
from test_nonrenewable import rotation


FLAT = Limits(max_depth=0)
SEEDS = (0xD030A416, 0x54424B29, 0x3B014D41)
BUILD = Path(__file__).resolve().parents[1] / "build"


def codec_path():
    path = native_executable("pid", variable="PID_C_EXE")
    if not path.is_file():
        raise unittest.SkipTest("compile build/pid first, or set PID_C_EXE")
    return path


@dataclass(frozen=True)
class Program:
    label: str
    pid: int
    limits: Limits | None
    rows: tuple
    values: tuple
    horizons: tuple

    @property
    def request(self):
        return f"{self.pid} {bounds(self.limits or Limits())}"


def make_program(label, rows, values, horizons, limits=None):
    pid, names = encode(rows, limits=limits, index_to_name=True)
    indices = {name: index for index, name in enumerate(names)}

    def rename(roles):
        return tuple(tuple(sorted(indices[value] for value in role)) for role in roles)

    def rename_body(body):
        return tuple(Call(rename(row.header), rename_body(row.body))
                     if isinstance(row, Call) else rename(row) for row in body)

    return Program(label, pid, limits, rename_body(rows),
                   tuple(values[name] for name in names), horizons)


def flat_programs(mode):
    for case in flat_directed():
        yield make_program(case.name, case.rows, case.values, (1, case.horizon), FLAT)
    for seed in SEEDS[:1] if mode == "fast" else SEEDS:
        for case in random_cases(seed, 48 if mode == "fast" else 300):
            yield make_program(f"{seed:#x}/{case.name}", case.rows, case.values,
                               (case.horizon,), FLAT)


def hierarchical_programs(mode):
    for index, rows in enumerate((RESTORED_CHILD_GUARD, NESTED_GUARD,
                                  CHILD_GROUPS, REARM_NEXT_PASS)):
        yield make_program(f"directed/{index}", rows, (1, 2, 0, 3, 1, 2, 0, 4, 0),
                           (0, 1, 3, 9))
    for seed in SEEDS[:1] if mode == "fast" else SEEDS:
        rng = random.Random(seed ^ 0x38D5)
        for index in range(36 if mode == "fast" else 160):
            width = rng.randrange(4, 9)
            bits = (3, 64, 129, 256)[index % 4]
            values = [rng.getrandbits(bits) if rng.randrange(3) else 0
                      for _ in range(width)]

            def ordinary():
                names = rng.sample(range(width), width)
                source = rng.randrange(1, 3)
                guard = rng.randrange(min(2, width-source)+1)
                target_at = source + guard
                target = rng.randrange(min(2, width-target_at)+1)
                return (tuple(names[:source]), tuple(names[source:target_at]),
                        tuple(names[target_at:target_at+target]))

            def body(depth, force_call):
                rows = [ordinary() for _ in range(rng.randrange(1, 5))]
                if depth and (force_call or rng.randrange(2)):
                    for _ in range(rng.randrange(1, 3)):
                        # Unique timers stay small in the literal interpreter.
                        timer = len(values)
                        values.append(rng.randrange(4))
                        targets = (len(values),) if rng.randrange(2) else ()
                        if targets:
                            values.append(rng.randrange(3))
                        guards = (rng.randrange(width),) if rng.randrange(2) else ()
                        child = Call(((timer,), guards, targets), body(depth-1, False))
                        rows.insert(rng.randrange(len(rows)+1), child)
                return tuple(rows)

            rows = body(1 + index % 3, True)
            horizon = (0, 1, 2, 5, 13, 31)[index % 6]
            yield make_program(f"{seed:#x}/hierarchy/{index}", rows, values, (horizon,))


class LiteralTrace:
    """Record first zero at pass boundaries and recognize literal state cycles."""

    def __init__(self, rows, initial, horizon):
        self.states = [initial]
        self.zeros = [0 if value == 0 else None for value in initial]
        self.cycle = None
        seen = {initial: 0}
        for step in range(1, horizon+1):
            state = literal_hierarchy(rows, self.states[-1], 1)[0]
            for coordinate, value in enumerate(state):
                if value == 0 and self.zeros[coordinate] is None:
                    self.zeros[coordinate] = step
            previous = seen.get(state)
            if previous is not None:
                self.cycle = previous, step-previous
                break
            seen[state] = step
            self.states.append(state)

    def state_at(self, step):
        if step < len(self.states):
            return self.states[step]
        start, period = self.cycle
        return self.states[start + (step-start) % period]


def large_cases():
    fuel = (1 << 96) + 17
    initial = (fuel, 1, 0, (1 << 256) + 9, 3, 0)
    rows = (((0, 1), (), (2,)), ((2,), (), (1,)),
            ((4,), (), (3, 5)), ((5,), (), (4,)))
    program = make_program("wide flat", rows, initial, (), FLAT)
    # The raw variables enter in order 0, 1, 2, 4, 3, 5.
    stop = program.rows[0][0][0]
    for horizon in (fuel-1, fuel, fuel+1):
        elapsed = min(horizon, fuel)
        expected = (fuel-elapsed, 1, 0, 3, initial[3]+3*elapsed, 0)
        yield program, horizon, stop, (expected, elapsed, fuel, horizon >= fuel)
    for nested in (False, True):
        pid, values, expected, horizon, stop = shared_sinks_case(nested)
        program = Program(f"wide hierarchy/{nested}", pid, None, (), values, ())
        yield program, horizon, stop, (expected, horizon, horizon, True)


class DifferentialTests(unittest.TestCase):
    mode = "fast"

    def check_result(self, result, trace, horizon, stop):
        values, steps, first, terminated = result
        expected = None if stop is None else trace.zeros[stop]
        found = expected is not None and expected <= horizon
        elapsed = expected if found else horizon
        self.assertEqual((tuple(values), steps, terminated),
                         (trace.state_at(elapsed), elapsed, found))
        if found or stop is None:
            self.assertEqual(first, expected)
        elif first is not None:
            self.assertGreater(first, horizon)
            if expected is not None or trace.cycle or first < len(trace.states):
                self.assertEqual(first, expected)

    def check_date(self, status, steps, trace, horizon, stop, *, require_cycle_proof=False):
        expected = trace.zeros[stop]
        if require_cycle_proof and expected is None:
            self.assertIsNotNone(trace.cycle, "the literal oracle must close the orbit")
            self.assertEqual(status, "NEVER", "the closed orbit keeps this coordinate positive")
        if expected is not None and expected <= horizon:
            self.assertEqual((status, steps), ("FOUND", expected))
        elif status == "NEVER":
            self.assertIsNone(expected, "a later literal pass reaches zero")
        else:
            self.assertEqual((status, steps), ("UP_TO", horizon))

    def check_python(self, pool, program, *, require_cycle_proof=False):
        self.assertEqual(decode(program.pid, limits=program.limits), program.rows)
        analysis = pool.analyze(program.pid, program.limits)
        self.assertEqual(analysis.width, len(program.values))
        trace = LiteralTrace(program.rows, program.values, max(program.horizons)+64)
        for horizon in program.horizons:
            with self.subTest(T=horizon):
                result = analysis.evaluate(program.values, horizon)
                self.check_result((result.values, result.steps, result.first_zero,
                                   result.terminated), trace, horizon, None)
                for stop in range(analysis.width):
                    with self.subTest(stop=stop):
                        date = analysis.first_zero_until(program.values, horizon, stop)
                        self.check_date(date.status, date.steps, trace, horizon, stop,
                                        require_cycle_proof=require_cycle_proof)
                        result = analysis.evaluate(program.values, horizon, stop_variable=stop)
                        self.check_result((result.values, result.steps, result.first_zero,
                                           result.terminated), trace, horizon, stop)

    def check_native(self, native, program, *, require_cycle_proof=False):
        info = native.request("analyze " + program.request)
        self.assertEqual(info["width"], len(program.values))
        identifier = info["id"]
        trace = LiteralTrace(program.rows, program.values, max(program.horizons)+64)
        for horizon in program.horizons:
            with self.subTest(T=horizon):
                result = native_query(native, "applyl0", identifier, program.values, horizon)
                self.assertEqual(tuple(result["values"]), trace.state_at(horizon))
                for stop in range(info["width"]):
                    with self.subTest(stop=stop):
                        date = native_query(native, "firstzerountil", identifier,
                                            program.values, horizon, stop)
                        self.check_date(date["status"], date["steps"], trace, horizon, stop,
                                        require_cycle_proof=require_cycle_proof)
                        result = native_query(native, "evaluatel0", identifier,
                                              program.values, horizon, stop)
                        self.check_result((result["values"], result["steps"], result["first_zero"],
                                           result["terminated"]), trace, horizon, stop)

    def corpus(self):
        yield from flat_programs(self.mode)
        yield from hierarchical_programs(self.mode)

    def test_literal_python(self):
        pool = Pool()
        for program in self.corpus():
            with self.subTest(case=program.label, pid=program.pid, values=program.values):
                self.check_python(pool, program)

    def test_literal_gmp(self):
        with Native() as native:
            for program in self.corpus():
                with self.subTest(case=program.label, pid=program.pid, values=program.values):
                    self.check_native(native, program)

    def test_native_codec_on_generated_roots(self):
        executable = codec_path()
        queries = []
        for program in self.corpus():
            pid = program.pid
            queries.append(("decode " + program.request, tree_events(program.rows)))
            if program.limits == FLAT:
                canonical_pid, _ = encode(program.rows)
                source, target = bounds(FLAT), bounds(Limits())
                queries.append((f"translate {pid} {source} {target}", canonical_pid))
                queries.append((f"translate {canonical_pid} {target} {source}", pid))
        result = subprocess.run(
            [str(executable), "--batch"],
            input="".join(command + "\n" for command, _ in queries),
            capture_output=True, text=True, encoding="ascii", timeout=120, check=True)
        self.assertEqual(result.stderr, "")
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), len(queries))
        for (command, expected), line in zip(queries, lines):
            with self.subTest(command=command):
                self.assertEqual(json.loads(line), expected)

    def test_large_integer_dates_python(self):
        pool = Pool()
        for program, horizon, stop, expected in large_cases():
            with self.subTest(case=program.label, T=horizon):
                analysis = pool.analyze(program.pid, program.limits)
                result = analysis.evaluate(program.values, horizon, stop_variable=stop)
                self.assertEqual((result.values, result.steps, result.first_zero,
                                  result.terminated), expected)
                date = analysis.first_zero_until(program.values, horizon, stop)
                self.assertEqual((date.status, date.steps),
                                 ("FOUND" if expected[3] else "UP_TO", expected[1]))

    def test_large_integer_dates_gmp(self):
        with Native() as native:
            for program, horizon, stop, expected in large_cases():
                with self.subTest(case=program.label, T=horizon):
                    identifier = native.request("analyze " + program.request)["id"]
                    result = native_query(native, "evaluatel0", identifier,
                                          program.values, horizon, stop)
                    self.assertEqual((tuple(result["values"]), result["steps"],
                                      result["first_zero"], result["terminated"]), expected)
                    date = native_query(native, "firstzerountil", identifier,
                                        program.values, horizon, stop)
                    self.assertEqual((date["status"], date["steps"]),
                                     ("FOUND" if expected[3] else "UP_TO", expected[1]))

    def test_sqlite_crossed_learning(self):
        flat = list(flat_programs("fast"))
        hierarchical = list(hierarchical_programs("fast"))
        # The same three-position rotation has disjoint support orbits. A full
        # ring stays positive at every boundary. A hole reaches each position.
        rows = rotation((0, 1, 2), 3)
        python_support = make_program("full ring", rows, (2, 3, 5, 0), (17,), FLAT)
        gmp_support = make_program("ring with a hole", rows, (2, 0, 5, 0), (17,), FLAT)
        shared = [python_support, max(flat, key=lambda case: case.pid),
                  hierarchical[1], max(hierarchical, key=lambda case: case.pid)]
        native_only = next(case for case in hierarchical
                           if case.pid.bit_length() > 64 and case not in shared)
        self.assertGreater(shared[-1].pid.bit_length(), 64)
        self.assertGreater(native_only.pid.bit_length(), 64)

        pool = Pool()
        self.check_python(pool, python_support, require_cycle_proof=True)
        cold = pool.stats()["successor_computations"]
        self.assertGreater(cold, 0)
        self.check_python(pool, python_support, require_cycle_proof=True)
        self.assertEqual(pool.stats()["successor_computations"], cold)
        for program in shared[1:]:
            self.check_python(pool, program)
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD, prefix="differential ") as tmp:
            path = Path(tmp) / "cross.sqlite"
            pool.save(path)
            with Native() as native:
                requests = " ".join(program.request for program in shared)
                self.assertEqual(native.request(
                    f"loadselectedlearned {len(shared)} {requests} {path}")["loaded"], len(shared))
                self.assertGreater(native.request("stats")["nodes"], 0)
                before = native.request("stats")["successor_computations"]
                self.check_native(native, python_support, require_cycle_proof=True)
                self.assertEqual(native.request("stats")["successor_computations"], before)
                self.check_native(native, gmp_support)
                extended = native.request("stats")["successor_computations"]
                self.assertGreater(extended, before)
                self.check_native(native, gmp_support)
                self.check_native(native, python_support, require_cycle_proof=True)
                self.assertEqual(native.request("stats")["successor_computations"], extended)
                for program in (*shared[1:], native_only):
                    with self.subTest(engine="GMP", pid=program.pid):
                        self.check_native(native, program)
                native.request(f"save {path}")

            reopened = Pool()
            programs = [(program.pid, program.limits or Limits())
                        for program in (*shared, native_only)]
            reopened.load(path, programs=programs, learned=True)
            self.assertEqual(reopened.stats()["analyses"], len(programs))
            before = reopened.stats()["successor_computations"]
            self.check_python(reopened, gmp_support)
            self.check_python(reopened, python_support, require_cycle_proof=True)
            self.assertEqual(reopened.stats()["successor_computations"], before)
            for program in (*shared[1:], native_only):
                with self.subTest(engine="Python", pid=program.pid):
                    self.check_python(reopened, program)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("fast", "long"), default="fast")
    parser.add_argument("--require-native", action="store_true")
    args = parser.parse_args()
    if args.require_native:
        try:
            codec_path()
            with Native():
                pass
        except unittest.SkipTest as exc:
            parser.error(str(exc))
    DifferentialTests.mode = args.mode
    unittest.main(argv=[__file__], verbosity=2)


if __name__ == "__main__":
    main()
