"""Forced all-input flat recipes: Python, GMP and independent original PCs."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import json
import os
import subprocess
from collections import deque
from tempfile import TemporaryFile
import unittest

from d0_binary import tree_unpack
from l0_flat import FlatPlan, FlatUnavailable
from l0_generic import GenericPlan
from l0_words import Ledger
from native_test_paths import BUILD, native_timeout
from test_l0_generic_wire import native_sessions, require_native_driver
from test_l0_total_regression import cases, literal, random_cases


def wire_rows(rows):
    fields = []
    for row in rows:
        for role in row:
            fields.extend((len(role), *role))
    return ' '.join(map(str, fields))


class ForcedFlat(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.driver = require_native_driver()
        BUILD.mkdir(exist_ok=True)

    def native(self, mode, header, commands, expected, case):
        request = '\n'.join((header, *commands, ''))
        try:
            # Windows communicate() can block writing a pipe before checking
            # its timeout. A regular input file keeps the deadline effective.
            with TemporaryFile(dir=BUILD) as source:
                source.write(request.encode('ascii'))
                source.seek(0)
                result = subprocess.run([self.driver, mode], stdin=source, capture_output=True,
                                        timeout=native_timeout(30), check=False)
        except subprocess.TimeoutExpired as error:
            received = (error.stdout or b'').count(b'\n')
            pending = commands[received] if received < len(commands) else 'process exit'
            if not commands:
                pending = header
            stderr = (error.stderr or b'').decode(errors='replace')
            self.fail(f'{case} timed out after {error.timeout}s with {received}/{expected} replies'
                      f'\nInput: {header}\nPending: {pending}\nStderr: {stderr}')
        stderr = result.stderr.decode(errors='replace')
        self.assertEqual(result.returncode, 0, f'{case}: {stderr}')
        self.assertEqual(stderr, '', case)
        replies = result.stdout.decode('ascii').splitlines()
        self.assertEqual(len(replies), expected, case)
        return iter(replies)

    def test_directed_and_random_full_state_all_stops(self):
        count = int(os.environ.get('L0_FLAT_CASES', 160))
        admitted = 0
        contexts = deque()

        def requests():
            nonlocal admitted
            for case in (*cases(), *random_cases(202610220024, count)):
                try:
                    python = FlatPlan(case.rows, len(case.values))
                except FlatUnavailable:
                    continue
                admitted += 1
                width = len(case.values)
                queries = [(horizon, stop) for horizon in (0, 1, 17, 129)
                           for stop in (None, *range(width))]
                values = ' '.join(map(str, case.values))
                header = f'{width} {len(case.rows)} {wire_rows(case.rows)}'
                # Cooking depends on the word. Exercise all queries and snapshots
                # on one admitted native plan, as the Python plan above does.
                commands = ['C']
                for horizon, stop in queries:
                    variable = -1 if stop is None else stop
                    commands.extend((f'R {horizon} {variable} 0 {values}', 'X'))
                    if stop is not None:
                        commands.append(f'R {horizon} {stop} 1 {values}')
                contexts.append((case, python, width, queries))
                yield case.name, header, commands
                del python

        for replies in native_sessions(self.driver, requests()):
            case, python, width, queries = contexts.popleft()
            self.assertEqual(json.loads(next(replies))['flat'], 1, case.name)
            restored_plans = {}

            for horizon, stop in queries:
                context = case.name, horizon, stop
                expected = literal(case.rows, case.values, horizon, stop)
                got = tuple(map(int, next(replies).split()))
                image = bytes.fromhex(next(replies))
                self.assertEqual(got[1:], (expected.steps, *expected.values), context)
                py = python.run(case.values, horizon, stop)
                self.assertEqual((py.steps, py.values), (expected.steps, expected.values), context)
                restored = restored_plans.get(image)
                if restored is None:
                    restored = GenericPlan.restore(case.rows, width, tree_unpack(image), ledger=Ledger())
                    restored_plans[image] = restored
                again = restored.run(case.values, horizon, stop)
                self.assertEqual((again.steps, again.values), (expected.steps, expected.values), context)
                if stop is not None:
                    status, steps = map(int, next(replies).split())
                    self.assertEqual(status == 0, expected.status == 'FOUND', context)
                    if expected.status == 'FOUND':
                        self.assertEqual(steps, expected.steps, context)
            del python, restored_plans, restored
        self.assertFalse(contexts)
        self.assertGreater(admitted, count//3)

    def test_huge_dead_observer_and_persistent_big_survivor(self):
        rows = (((0, 1), (), (2,)), ((3,), (), (4, 5)),
                ((4,), (), (3,)), ((5,), (), (3,)),
                ((3,), (1,), ()), ((2,), (), (1,)))
        count = (1 << 4096)+31337
        for tail in ((), (1 << 8192,)):
            values = (count, 1, 0, 1, 0, 0)+tail
            coordinates = ' '.join(map(str, values))
            for stop in (None, 3):
                variable = -1 if stop is None else stop
                request = f'{len(values)} {len(rows)} {count+1} {variable} 4 {wire_rows(rows)} {coordinates}'
                result, state, admitted = self.native(
                    '--protocol', request, (), 3, f'big survivor width={len(values)} stop={stop}')
                got = tuple(map(int, result.split()))
                snapshot = tree_unpack(bytes.fromhex(state))
                self.assertEqual(int(admitted), 1)
                self.assertEqual(got[1:], (count+1, 0, 1, 0, 0, 0, 0, *tail))
                loaded = GenericPlan.restore(rows, len(values), snapshot)
                self.assertEqual(loaded.run(values, count+1, stop).values, (0, 1, 0, 0, 0, 0)+tail)


if __name__ == '__main__':
    unittest.main()
