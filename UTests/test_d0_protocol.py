"""Seeded tests for d0 --batch framing, session recovery and SQLite interchange.

Run discovery for the fast bank or this file with --mode long for more sessions.
D0_CPP_EXE selects the native driver. Set --require-native in CI.
"""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
from queue import Empty, Queue
import random
import subprocess
import tempfile
from threading import Thread
from time import monotonic
import unittest

from d0 import Pool
from native_test_paths import BUILD, native_executable
from pid import Limits
from test_pid_differential import (FLAT, LiteralTrace, flat_programs,
                                   hierarchical_programs, make_program)


ROOT = Path(__file__).resolve().parents[1]
SEEDS = (0x21F918, 0xBA37C4, 0x7E1325)
ROOTS_PER_KIND = {"fast": 8, "long": 90}
REQUEST_TIMEOUT = 15
SESSION_TIMEOUT = {"fast": 30, "long": 120}


def driver():
    path = native_executable("d0", variable="D0_CPP_EXE")
    if not path.is_file():
        raise unittest.SkipTest("compile C++/SQLite build/d0 first, or set D0_CPP_EXE")
    return path


class Protocol:
    def __init__(self, process, duration):
        self.process = process
        self.deadline = monotonic() + duration
        self.lines = Queue()
        self.reader = Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self):
        try:
            for line in self.process.stdout:
                self.lines.put(line)
        except (OSError, UnicodeError) as exc:
            self.lines.put(exc)
        finally:
            self.lines.put(None)

    def send(self, line):
        try:
            self.process.stdin.write(line + "\n")
            self.process.stdin.flush()
        except OSError as exc:
            raise AssertionError(f"could not send request {line!r}") from exc

    def request(self, line, *, invalid=False):
        self.send(line)
        remaining = min(REQUEST_TIMEOUT, self.deadline - monotonic())
        try:
            response = self.lines.get(timeout=max(remaining, 0))
        except Empty:
            raise AssertionError(f"native protocol timed out on {line!r}") from None
        if isinstance(response, Exception):
            raise AssertionError(f"could not read response to {line!r}") from response
        if response is None:
            raise AssertionError(f"native protocol closed while processing {line!r}")
        if not response.endswith("\n"):
            raise AssertionError(f"unterminated response to {line!r}: {response!r}")
        try:
            result = json.loads(response)
        except ValueError as exc:
            raise AssertionError(f"invalid JSON for {line!r}: {response!r}") from exc
        if not isinstance(result, dict):
            raise AssertionError((line, result))
        if invalid:
            if set(result) != {"error"} or not isinstance(result["error"], str) or not result["error"]:
                raise AssertionError((line, result))
        elif "error" in result:
            raise AssertionError((line, result))
        return result


@contextmanager
def running(path, duration):
    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryFile(dir=BUILD) as diagnostics:
        with subprocess.Popen(
                [str(path), "--batch"], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=diagnostics, text=True, encoding="utf-8") as process:
            protocol = Protocol(process, duration)
            try:
                yield protocol
                process.stdin.close()
                process.wait(timeout=REQUEST_TIMEOUT)
            except (AssertionError, OSError, subprocess.TimeoutExpired) as exc:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=REQUEST_TIMEOUT)
                diagnostics.seek(0)
                report = diagnostics.read().decode("utf-8", errors="replace")
                raise AssertionError(
                    f"{exc}\nnative exit {process.returncode}, stderr: {report}") from exc
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=REQUEST_TIMEOUT)
                protocol.reader.join(timeout=REQUEST_TIMEOUT)
            if protocol.reader.is_alive():
                raise AssertionError("native protocol did not close stdout")
            diagnostics.seek(0)
            report = diagnostics.read().decode("utf-8", errors="replace")
            pending = protocol.lines.get_nowait()
            if process.returncode or report or pending is not None:
                raise AssertionError((process.returncode, report, pending))


def query(operation, identifier, horizon, values, stop=None):
    prefix = (operation, identifier, horizon) if stop is None else (
        operation, identifier, horizon, stop)
    return " ".join(map(str, (*prefix, len(values), *values)))


def spaced(rng, command):
    return rng.choice(("", " ", "\t")) + rng.choice((" ", "  ", "\t", " \t")).join(
        command.split()) + rng.choice(("", " ", "\t"))


def malformed(rng, identifier, program, horizon, stop, values):
    """Small malformed arguments that fail before any expensive computation."""
    vector = " ".join(map(str, values))
    width = len(values)
    handle = "999999999"
    requests = (
        f"analysis {identifier} surprise",
        "analysis +-1",
        "analysis " + str(1 << 100),
        f"analyze {program.pid} - - -",
        f"analyze {program.pid} - - width -",
        f"applyl0 {identifier} {horizon} {width+1} {vector}",
        f"applyl0 {identifier} {horizon} {width} {vector} 0",
        f"applyl0 {identifier} 1.5 {width} {vector}",
        f"applyl0 {identifier} -1 {width} {vector}",
        query("applyl0", identifier, horizon, values[:-1]),
        query("applyl0", handle, horizon, values),
        query("evaluatel0", identifier, horizon, values, width),
        query("firstzerountil", identifier, horizon, values, -1),
        f"firstzerountil {identifier} {horizon} {stop} -1",
        f"firstzerountil {identifier} {horizon} {stop} {width}",
        f"firstzerountil {identifier} {horizon} {stop} {width} "
        + " ".join(map(str, (-1, *values[1:]))),
        f"activityfinite {handle}",
        f'unknown-"{rng.randrange(100)}"',
    )
    return rng.sample(requests, 4)


class ProtocolTests(unittest.TestCase):
    mode = "fast"

    def check_state_and_stop(self, session, identifier, program, values, horizon, stop, rng):
        trace = LiteralTrace(program.rows, values, horizon+64)
        wants = trace.zeros[stop]
        found = wants is not None and wants <= horizon
        expected_steps = wants if found else horizon
        state = query("applyl0", identifier, horizon, values)
        self.assertEqual(session.request(spaced(rng, state)),
                         {"values": list(trace.state_at(horizon))})
        bounded = session.request(spaced(
            rng, query("firstzerountil", identifier, horizon, values, stop)))
        if found:
            self.assertEqual(bounded, {"status": "FOUND", "steps": wants})
        elif bounded["status"] == "NEVER":
            self.assertIsNone(wants, "a later literal pass reaches zero")
        else:
            self.assertEqual(bounded, {"status": "UP_TO", "steps": horizon})
        evaluated = session.request(spaced(
            rng, query("evaluatel0", identifier, horizon, values, stop)))
        self.assertEqual((evaluated["values"], evaluated["steps"], evaluated["terminated"]),
                         (list(trace.state_at(expected_steps)), expected_steps, found))
        first = evaluated["first_zero"]
        if found:
            self.assertEqual(first, wants)
        elif first is not None:
            self.assertGreater(first, horizon)
            if wants is not None or trace.cycle is not None or first < len(trace.states):
                self.assertEqual(first, wants)

    def check_matrix(self, session, rng, handle):
        # (x,y,z) -> (x+y,y,z), evaluated by integer arithmetic.
        x, y, z = (rng.getrandbits(bits) for bits in (129, 64, 7))
        horizon = rng.randrange(33)
        self.assertEqual(session.request(query("apply", handle, horizon, (x, y, z))),
                         {"values": [x+horizon*y, y, z]})
        self.assertEqual(session.request(f"power {handle} {horizon}"),
                         {"matrix": [[1, horizon, 0], [0, 1, 0], [0, 0, 1]]})

    def test_mixed_seeded_sessions(self):
        executable = driver()
        per_kind = ROOTS_PER_KIND[self.mode]
        flat, hierarchy = list(flat_programs(self.mode)), list(hierarchical_programs(self.mode))
        for seed in SEEDS:
            rng = random.Random(seed)
            programs = rng.sample(flat, per_kind) + rng.sample(hierarchy, per_kind)
            rng.shuffle(programs)
            with running(executable, SESSION_TIMEOUT[self.mode]) as session:
                matrix = session.request("matrix 3 1 1 0 0 1 0 0 0 1")["id"]
                for index, program in enumerate(programs):
                    with self.subTest(seed=f"{seed:#x}", case=index, pid=program.pid):
                        response = session.request(spaced(rng, "analyze " + program.request))
                        self.assertEqual(response["width"], len(program.values))
                        self.assertTrue(response["available"])
                        identifier = response["id"]
                        horizon = rng.choice((*program.horizons, 0, 1, 5, 11, 23))
                        # Timers generated by hierarchical_programs stay at most 3.
                        values = tuple(rng.randrange(4) if value < 4 else value ^ rng.randrange(8)
                                       for value in program.values)
                        stop = rng.randrange(len(values))
                        for command in malformed(rng, identifier, program, horizon, stop, values):
                            with self.subTest(request=command):
                                before = session.request(f"analysis {identifier}")
                                session.request(spaced(rng, command), invalid=True)
                                self.assertEqual(session.request(f"analysis {identifier}"), before)
                                self.check_state_and_stop(
                                    session, identifier, program, values, horizon, stop, rng)
                        session.send(" \t")
                        session.send("")
                        self.check_matrix(session, rng, matrix)

    def test_sqlite_mixed_selected_reopens(self):
        executable = driver()
        rng = random.Random(SEEDS[1])
        seed = make_program(
            "Python D0", (((1,), (), (2,)), ((0,), (), (1,))), (2, 3, 5), (16,), FLAT)
        fresh = make_program(
            "GMP D0", (((2,), (), (0,)), ((1,), (), (2,)), ((0,), (), (3,))),
            (2, 3, 5, 7), (16,), FLAT)
        hierarchical = max(hierarchical_programs("fast"), key=lambda program: program.pid)
        self.assertGreater(hierarchical.pid.bit_length(), 64)
        excluded = next(program for program in flat_programs("fast") if program.pid != seed.pid)

        pool = Pool()
        for program in (seed, hierarchical, excluded):
            pool.analyze(program.pid, program.limits).apply(program.values, 16)
        self.assertGreater(pool.stats()["nodes"], 0)
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD, prefix="protocol database ") as tmp:
            path = Path(tmp) / "test.sqlite"
            pool.save(path)
            relative = path.relative_to(ROOT).as_posix()
            quoted = f'"{relative}"'
            selected = f"2 {seed.request} {hierarchical.request} {quoted}"
            load = "loadselectedlearned " + selected

            with running(executable, SESSION_TIMEOUT[self.mode]) as session:
                session.request(f'loadselectedlearned 1 {seed.request} "{relative}', invalid=True)
                self.assertEqual(session.request(load), {"loaded": 2})
                self.assertGreater(session.request("stats")["nodes"], 0)
                before = session.request("stats")["successor_computations"]
                identifier = session.request("analyze " + seed.request)["id"]
                self.check_state_and_stop(session, identifier, seed, seed.values, 16, 0, rng)
                self.assertEqual(session.request("stats")["successor_computations"], before)
                session.request(load, invalid=True)  # An open engine cannot be replaced.
                session.request(f'save "{relative}/missing.sqlite"', invalid=True)
                self.check_state_and_stop(session, identifier, seed, seed.values, 16, 0, rng)
                for program in (fresh, hierarchical):
                    info = session.request("analyze " + program.request)
                    for stop in range(info["width"]):
                        self.check_state_and_stop(
                            session, info["id"], program, program.values, 16, stop, rng)
                self.assertGreater(session.request("stats")["successor_computations"], before)
                self.assertEqual(session.request("save " + quoted), {"saved": True})

            with running(executable, SESSION_TIMEOUT[self.mode]) as session:
                self.assertEqual(session.request("loadselected " + selected), {"loaded": 2})
                self.assertEqual(session.request("stats")["nodes"], 0)
                identifier = session.request("analyze " + seed.request)["id"]
                self.check_state_and_stop(session, identifier, seed, seed.values, 16, 0, rng)
                self.assertGreater(session.request("stats")["successor_computations"], 0)

            reopened = Pool().load(path, programs=[(fresh.pid, FLAT), hierarchical.pid])
            self.assertEqual(reopened.stats()["analyses"], 2)
            for program in (fresh, hierarchical):
                analysis = reopened.analyze(program.pid, program.limits)
                trace = LiteralTrace(program.rows, program.values, 80)
                before = reopened.stats()["successor_computations"]
                self.assertEqual(analysis.apply(program.values, 16), trace.state_at(16))
                if program == fresh:
                    self.assertEqual(reopened.stats()["successor_computations"], before)
                for stop, first in enumerate(trace.zeros):
                    expected = first if first is not None and first <= 16 else None
                    result = analysis.evaluate(program.values, 16, stop_variable=stop)
                    elapsed = 16 if expected is None else expected
                    self.assertEqual((result.values, result.steps, result.terminated),
                                     (trace.state_at(elapsed), elapsed, expected is not None))
                    if expected is not None:
                        self.assertEqual(result.first_zero, expected)
            preserved = Pool().load(path, programs=[(excluded.pid, excluded.limits or Limits())])
            self.assertEqual(preserved.stats()["analyses"], 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=tuple(ROOTS_PER_KIND), default="fast")
    parser.add_argument("--require-native", action="store_true")
    args = parser.parse_args()
    if args.require_native:
        try:
            driver()
        except unittest.SkipTest as exc:
            parser.error(str(exc))
    ProtocolTests.mode = args.mode
    unittest.main(argv=[__file__], verbosity=2)


if __name__ == "__main__":
    main()
