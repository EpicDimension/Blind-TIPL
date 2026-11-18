"""Direct Python/C++ original-PC cache interoperability, including BIG orbits."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import json
from itertools import islice
from random import Random
import subprocess
from tempfile import TemporaryFile
import unittest

from d0_binary import tree_pack, tree_unpack
from l0_generic import GenericPlan
from native_test_paths import BUILD, native_executable, native_timeout

def require_native_driver():
    path = native_executable('test_l0_generic', variable='L0_GENERIC_EXE',
                             legacy='l0_generic_native/test_l0_generic_native')
    if path.is_file():
        return str(path)
    raise unittest.SkipTest('build the native L0 driver or set L0_GENERIC_EXE')


def wire_request(rows, values, horizon, stop, snapshot):
    parts = [str(len(values)), str(len(rows)), str(horizon), str(-1 if stop is None else stop),
             '2' if snapshot is None else '3']
    for row in rows:
        for role in row:
            parts.append(str(len(role)))
            parts.extend(map(str, role))
    parts.extend(map(str, values))
    if snapshot is not None:
        parts.append(tree_pack(snapshot).hex())
    return ' '.join(parts)+'\n'


def wire_reply(state, snapshot):
    return tuple(map(int, state.split())), tree_unpack(bytes.fromhex(snapshot))


def native(rows, values, horizon, stop=None, snapshot=None):
    executable = require_native_driver()
    process = subprocess.run([executable, '--protocol'],
                             input=wire_request(rows, values, horizon, stop, snapshot),
                             capture_output=True, text=True, timeout=native_timeout(30), check=False)
    if process.returncode:
        raise AssertionError(process.stderr)
    lines = process.stdout.splitlines()
    return wire_reply(lines[0], lines[1])


def native_sessions(executable, requests):
    """Run bounded independent sessions with case/command failure diagnostics."""
    pending = iter(requests)
    BUILD.mkdir(exist_ok=True)
    while batch := list(islice(pending, 16)):
        expected = sum(len(commands) for _, _, commands in batch)
        try:
            # A regular input file keeps the Windows process timeout effective.
            with TemporaryFile(dir=BUILD) as source:
                source.write(f'{len(batch)}\n'.encode('ascii'))
                for _, header, commands in batch:
                    source.write(('\n'.join((header, *commands, 'Q', ''))).encode('ascii'))
                source.seek(0)
                process = subprocess.run([executable, '--session-batch'], stdin=source,
                                         capture_output=True, timeout=native_timeout(30))
        except subprocess.TimeoutExpired as error:
            completed = (error.stdout or b'').count(b'\n')
            stderr = (error.stderr or b'').decode(errors='replace')
            remaining = completed
            for label, _, commands in batch:
                if remaining < len(commands):
                    command = commands[remaining]
                    break
                remaining -= len(commands)
            else:
                label, command = batch[-1][0], 'process exit'
            raise AssertionError(f'{label} timed out after {completed}/{expected} replies'
                                 f'\nPending: {command}\nStderr: {stderr}') from error
        lines = process.stdout.decode('ascii').splitlines()
        stderr = process.stderr.decode(errors='replace')
        if process.returncode or len(lines) != expected or stderr:
            completed = len(lines)
            for label, _, commands in batch:
                if completed < len(commands):
                    command = commands[completed]
                    break
                completed -= len(commands)
            else:
                label, command = batch[-1][0], 'process exit'
            raise AssertionError(f'{label}: driver returned {process.returncode}, '
                                 f'{len(lines)}/{expected} replies\nPending: {command}\nStderr: {stderr}')
        start = 0
        for _, _, commands in batch:
            end = start + len(commands)
            yield iter(lines[start:end])
            start = end


class GenericWire(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.executable = require_native_driver()

    def test_batched_sessions_match_legacy_and_restart_each_ledger(self):
        def request(rows, width, values):
            fields = [str(width), str(len(rows))]
            for row in rows:
                for role in row:
                    fields.extend(map(str, (len(role), *role)))
            return ' '.join(fields), [
                'C', 'R 129 -1 0 '+' '.join(map(str, values)), 'X', 'P',
            ]

        first = request((((0, 1), (), (2,)), ((2,), (), (0, 1))), 3, (7, 3, 0))
        other = request((((0,), (), (1,)),), 2, (9, 4))
        requests = [(f'independent session {index}', *case)
                    for index, case in enumerate((first, other, first))]

        def normalized(lines):
            return [json.dumps({key: value for key, value in json.loads(line).items() if key != 'ns'},
                               sort_keys=True) if line.startswith('{') else line
                    for line in lines]

        batched = [normalized(list(reply)) for reply in native_sessions(self.executable, requests)]
        for (label, header, commands), reply in zip(requests, batched, strict=True):
            legacy = subprocess.run([self.executable, '--session'],
                                    input='\n'.join((header, *commands, 'Q', '')),
                                    capture_output=True, text=True, timeout=native_timeout(30))
            self.assertEqual(legacy.returncode, 0, (label, legacy.stderr))
            self.assertEqual(reply, normalized(legacy.stdout.splitlines()), label)
        self.assertEqual(batched[0], batched[2])

    def test_session_batch_rejects_invalid_frames_with_case_diagnostic(self):
        for payload, diagnostic in (
            ('0\n', 'requires 1 to 16 cases'),
            ('17\n', 'requires 1 to 16 cases'),
            ('1\n', 'case 0: missing session header'),
            ('1\n2 1 1 0 0 1 1\n', 'case 0: truncated session before Q'),
            ('2\n2 1 1 0 0 1 1\nQ\n2 1 1 0 0 1 1\nBAD\n',
             'case 1: unknown session command'),
        ):
            with self.subTest(diagnostic=diagnostic):
                result = subprocess.run([self.executable, '--session-batch'], input=payload,
                                        capture_output=True, text=True, timeout=native_timeout(30))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(diagnostic, result.stderr)

    def test_forced_flat_sequences(self):
        from test_l0_total_regression import cases, literal
        rng = Random(202610220249)
        words = [(case.rows, len(case.values)) for case in cases()]
        for _ in range(60):
            n = rng.randrange(2, 8)
            rows = []
            for _ in range(rng.randrange(1, 5)):
                variables = list(range(n))
                rng.shuffle(variables)
                ns = rng.randrange(1, min(2, n)+1)
                ng = rng.randrange(min(2, n-ns)+1)
                nt = rng.randrange(min(2, n-ns-ng)+1)
                rows.append((tuple(variables[:ns]), tuple(variables[ns:ns+ng]),
                             tuple(variables[ns+ng:ns+ng+nt])))
            words.append((tuple(rows), n))
        requests, contexts = [], []
        for trial, (rows, n) in enumerate(words):
            initial = [str(n), str(len(rows))]
            for row in rows:
                for role in row:
                    initial.append(str(len(role)))
                    initial.extend(map(str, role))
            commands, checks = ['C'], []
            for query in range(24):
                horizon = (0, 1, 17, 129)[query % 4]
                values = tuple(rng.randrange(11) for _ in range(n))
                stop = rng.choice([None, *range(n)])
                expected = literal(rows, values, horizon, stop)
                checks.append((values, horizon, stop, expected))
                command = 'R '+str(horizon)+' '+str(-1 if stop is None else stop)
                commands.append(command+' 0 '+' '.join(map(str, values)))
                if stop is not None:
                    commands.append(command+' 1 '+' '.join(map(str, values)))
            commands.append('X')
            requests.append((f'forced wire trial {trial}, rows={rows!r}', ' '.join(initial), commands))
            contexts.append((rows, n, checks))
        admitted = 0
        for (rows, n, checks), replies in zip(contexts, native_sessions(self.executable, requests), strict=True):
            admitted += json.loads(next(replies))['flat']
            for values, horizon, stop, expected in checks:
                context = rows, values, horizon, stop
                response = tuple(map(int, next(replies).split()))
                self.assertEqual(response[1:], (expected.steps, *expected.values), context)
                self.assertEqual(response[0] == 0, expected.first_zero is not None, context)
                if stop is not None:
                    status, steps = map(int, next(replies).split())
                    self.assertEqual(status == 0, expected.first_zero is not None, context)
                    if status == 0:
                        self.assertEqual(steps, expected.steps, context)
            snapshot = tree_unpack(bytes.fromhex(next(replies)))
            restored = GenericPlan.restore(rows, n, snapshot)
            self.assertEqual(restored.run(values, horizon, stop).values, expected.values)
        self.assertGreaterEqual(admitted, 8)

    def test_global_fuel_calendar(self):
        # Fuel 0 is never a target. Between two strict fuel decreases the
        # original program is D0, so a repeated (fuel, zero mask) proves NEVER.
        rng = Random(202610220231)
        horizon = 1 << 128
        requests, contexts = [], []
        for trial in range(150):
            n = rng.randrange(3, 8)
            rows = []
            for pc in range(rng.randrange(1, 10)):
                variables = list(range(1, n))
                rng.shuffle(variables)
                sources = (0, variables.pop()) if pc == 0 else (variables.pop(),)
                available = [v for v in range(n) if v not in sources]
                rng.shuffle(available)
                ng = rng.randrange(min(2, len(available))+1)
                guards = tuple(available[:ng])
                targets = [v for v in available[ng:] if v != 0]
                targets = tuple(targets[:rng.randrange(min(2, len(targets))+1)])
                rows.append((sources, guards, targets))
            rows = tuple(rows)
            initial = [str(n), str(len(rows))]
            for row in rows:
                for role in row:
                    initial.append(str(len(role)))
                    initial.extend(map(str, role))
            commands, checks = [], []
            for query in range(3):
                values = (1+rng.randrange(6),)+tuple(rng.randrange(8) for _ in range(n-1))
                state, seen, found = list(values), set(), None
                while True:
                    if not state[0]:
                        found = len(seen)
                        break
                    key = state[0], tuple(bool(v) for v in state)
                    if key in seen:
                        break
                    seen.add(key)
                    for sources, guards, targets in rows:
                        if all(state[g] for g in guards):
                            quantity = min(state[s] for s in sources)
                            for source in sources:
                                state[source] -= quantity
                            for target in targets:
                                state[target] += quantity
                commands.append('R '+str(horizon)+' 0 1 '+' '.join(map(str, values)))
                checks.append((values, found))
            commands.append('X')
            requests.append((f'fuel wire trial {trial}, rows={rows!r}', ' '.join(initial), commands))
            contexts.append((trial, rows, n, checks))
        for (trial, rows, n, checks), replies in zip(contexts, native_sessions(self.executable, requests), strict=True):
            for values, found in checks:
                response = next(replies).split()
                self.assertTrue(response, trial)
                status, steps = map(int, response)
                self.assertIn(status, (1, 2) if found is None else (0,), (trial, rows, values))
                if found is not None:
                    self.assertEqual(steps, found, (trial, rows, values))
            snapshot = tree_unpack(bytes.fromhex(next(replies)))
            restored = GenericPlan.restore(rows, n, snapshot)
            result = restored.run_bounded(values, horizon, 0)
            self.assertIn(result.status, ('UP_TO', 'NEVER') if found is None else ('FOUND',))
            if found is not None:
                self.assertEqual(result.steps, found)

    def test_global_ledger_tables(self):
        from l0_clocks import certify
        from l0_words import Ledger, merge_proof_snapshots, normalize_proof_snapshot, _proof_records
        rng = Random(202610220224)
        ledger = Ledger()
        for trial in range(96):
            n = 1+trial % 4
            matrix = tuple(tuple(rng.randrange(-1, 3) if rng.randrange(3) else 0
                                 for _ in range(n)) for _ in range(n))
            for coordinate in range(n):
                reader = tuple(int(j == coordinate) for j in range(n))
                ledger.proofs[matrix, reader, 64] = certify(matrix, reader, max_bits=64)
        for matrix in (((0,),), ((2,),)):
            ledger.proofs[matrix, (1,), 0] = certify(matrix, (1,), max_bits=0)
        snapshot = ledger.snapshot()
        loaded = Ledger().restore_snapshot(snapshot)
        self.assertEqual(loaded.snapshot(), snapshot)

        def convert(command, *states):
            query = command+' '+' '.join(tree_pack(state).hex() for state in states)+'\n'
            process = subprocess.run([self.executable, '--ledger'], input=query, capture_output=True,
                                     text=True, timeout=30, check=False)
            if process.returncode:
                raise AssertionError(process.stderr)
            return tree_unpack(bytes.fromhex(process.stdout.strip()))

        self.assertEqual(convert('I', snapshot), snapshot)
        nodes, size, records = _proof_records(snapshot)
        legacy = (1, nodes, size, tuple((*key, value) for key, value in records.items()))
        self.assertEqual(convert('I', legacy), normalize_proof_snapshot(legacy))
        middle = len(legacy[3])//2
        left = legacy[:3]+(legacy[3][:middle],)
        right = legacy[:3]+(legacy[3][middle:],)
        self.assertEqual(convert('M', left, right), merge_proof_snapshots(left, right))
        self.assertEqual(convert('R', left, snapshot), snapshot)
        self.assertEqual(convert('R', snapshot, right), normalize_proof_snapshot(right))
        key, encoded = next((key, clock) for key, clock in records.items()
                            if clock and any(clock[4][0]))
        invalid = (*key, (encoded[0], encoded[1], encoded[2]+1, *encoded[3:]))
        with self.assertRaisesRegex(AssertionError, 'global clock identity fails'):
            convert('R', snapshot, (1, nodes, size, (invalid,)))
        malformed = list(snapshot)
        malformed[3] += ((-123456,),)
        process = subprocess.run([self.executable, '--ledger'], input='I '+tree_pack(tuple(malformed)).hex()+'\n',
                                 capture_output=True, text=True, timeout=30, check=False)
        self.assertNotEqual(process.returncode, 0)

    def test_random(self):
        rng = Random(2026102201)
        batch = []
        for trial in range(500):
            n = rng.randrange(1, 11)
            rows = []
            for _ in range(rng.randrange(14)):
                variables = list(range(n))
                rng.shuffle(variables)
                ns = rng.randrange(1, min(2, n)+1)
                ng = rng.randrange(min(2, n-ns)+1)
                nt = rng.randrange(min(2, n-ns-ng)+1)
                rows.append((tuple(variables[:ns]), tuple(variables[ns:ns+ng]),
                             tuple(variables[ns+ng:ns+ng+nt])))
            rows = tuple(rows)
            values = tuple(rng.randrange(30) for _ in range(n))
            horizon = rng.randrange(1, 257)
            stop = rng.choice([None, *range(n)])
            plan = GenericPlan(rows, n)
            expected = plan.run(values, horizon, stop)
            request = wire_request(rows, values, horizon, stop, plan.export())
            batch.append(((trial, rows, values, horizon, stop), expected, request))
            if len(batch) == 32:
                self.check_roundtrips(batch)
                batch.clear()
        if batch:
            self.check_roundtrips(batch)

    def check_roundtrips(self, batch):
        BUILD.mkdir(exist_ok=True)
        trials = batch[0][0][0], batch[-1][0][0]
        try:
            # Each protocol row constructs its own native Program. Use a file
            # so a blocked stdin pipe cannot bypass the Windows timeout.
            with TemporaryFile(dir=BUILD) as source:
                for _, _, request in batch:
                    source.write(request.encode('ascii'))
                source.seek(0)
                process = subprocess.run([self.executable, '--protocol'], stdin=source,
                                         capture_output=True, timeout=native_timeout(30))
        except subprocess.TimeoutExpired as error:
            completed = (error.stdout or b'').count(b'\n')//2
            stderr = (error.stderr or b'').decode(errors='replace')
            self.fail(f'Wire trials {trials} timed out after {completed}/{len(batch)} replies\n{stderr}')
        stderr = process.stderr.decode(errors='replace')
        self.assertEqual(process.returncode, 0, (trials, stderr))
        lines = process.stdout.decode('ascii').splitlines()
        self.assertEqual(len(lines), 2*len(batch), (trials, stderr))
        for (context, expected, _), state, image in zip(batch, lines[::2], lines[1::2], strict=True):
            _, rows, values, horizon, stop = context
            got, native_snapshot = wire_reply(state, image)
            self.assertEqual(got[1], expected.steps, context)
            self.assertEqual(got[2:], expected.values, context)
            restored = GenericPlan.restore(rows, len(values), native_snapshot)
            again = restored.run(values, horizon, stop)
            self.assertEqual((again.steps, again.values), (expected.steps, expected.values), context)

    def test_dead_big(self):
        rows = (((0, 1), (), (2,)), ((3,), (), (4, 5)), ((4,), (), (3,)),
                ((5,), (), (3,)), ((3,), (1,), ()), ((2,), (), (1,)))
        n = (1 << 4096)+31337
        for extra in ((), (1 << 8192,)):
            values = (n, 1, 0, 1, 0, 0)+extra
            plan = GenericPlan(rows, len(values))
            expected = plan.run(values, n+1)
            got, cache = native(rows, values, n+1, snapshot=plan.export())
            self.assertEqual(got[1:], (expected.steps, *expected.values))
            loaded = GenericPlan.restore(rows, len(values), cache)
            self.assertEqual(loaded.run(values, n+1).values, expected.values)

    def test_shared_big_words(self):
        from itertools import product
        rows = (((0, 1), (), (2,)), ((3,), (), (4, 5)), ((4,), (), (3,)),
                ((5,), (), (3,)), ((3,), (1,), ()), ((2,), (), (1,)))
        plan = GenericPlan(rows, 6)
        for a, x, y, z in product((0, 1, 2000), repeat=4):
            plan.run_bounded((1000, 1, a, x, y, z), 2000, 0)
        snapshot = plan.export()
        got, cache = native(rows, (1000, 1, 0, 1, 0, 0), 1001, snapshot=snapshot)
        self.assertEqual(got[2:], (0, 1, 0, 0, 0, 0))
        loaded = GenericPlan.restore(rows, 6, cache)
        self.assertEqual(loaded.run((1000, 1, 0, 1, 0, 0), 1001).values, got[2:])


if __name__ == '__main__':
    unittest.main()
