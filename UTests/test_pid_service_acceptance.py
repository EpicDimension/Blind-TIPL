"""PID service contract checked against standalone compiler invocations.

Run with ``python -B -m unittest -v test_pid_service_acceptance``. Set
``D0_CPP_EXE`` to the freshly compiled technical driver to include GMP.
The compiler tests also run independently of the service package.
"""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import contextlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import http.client
from importlib.util import find_spec
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import quote

from benchmark_pid_service import diagnostic_text, output_text
from compiler import compile_expression, compile_programs
from native_test_paths import native_executable, native_timeout
from lifetime import start_worker


ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / 'build'
TOKEN = 'acceptance-local-fixture-0bd69f55c83d2f41'
TERMINAL = {'succeeded', 'failed', 'cancelled'}
STATES = TERMINAL | {'queued', 'running'}
SUCCESS = {200, 201, 202}
WIDE_VALUE = (1 << 129) + (1 << 65) + 17
WIDE_SIZE = 20


@dataclass(frozen=True, slots=True)
class Case:
    entry: str
    files: dict[str, str]
    stdout: str
    returncode: int = 0
    optimize: bool = True
    diagnostics: tuple[str, ...] = ()

    def request(self):
        return {'entry': self.entry, 'files': self.files, 'optimize': self.optimize}


def wide_definition():
    names = [f'w{i}' for i in range(WIDE_SIZE)]
    previous, rows = 'x', []
    for i, name in enumerate(names):
        carried = f't{i}'
        targets = name if i == len(names)-1 else f'{name},{carried}'
        rows.append(f'({previous}||{targets})')
        previous = carried
    return ('program $wide(x) { 0=[' + ','.join(names) + ']\n' + '\n'.join(rows) + '\n}\n')


WIDE_CALL = f'$wide({WIDE_VALUE})'
WIDE_OUTPUT = ' '.join([str(WIDE_VALUE)] * WIDE_SIZE) + '\n'
ORDERED = Case('project/main.xd', {
    'project/main.xd': '\ufeff10\nimport "lib/á # unidad.xd"\n11\n' + WIDE_CALL + '\n12 13\n',
    'project/lib/á # unidad.xd': '20\nimport "sub/leaf.xd"\n21\n' + wide_definition(),
    'project/lib/sub/leaf.xd': '30\nprogram $pair(x) { 0=[y,y] (x||y) }\n$pair(31)\n',
}, '10\n20\n30\n31 31\n21\n11\n' + WIDE_OUTPUT + '12\n13\n', optimize=False)

INVALID_IMPORT = Case('main.xd', {
    'main.xd': '10\nimport "lib/broken.xd"\n11\n',
    'lib/broken.xd': '20\nprogram $bad(x) { (x||x) }\n',
}, '', returncode=2, diagnostics=('lib/broken.xd:2:',))

PARTIAL = Case('main.xd', {
    'main.xd': '10\nimport "lib/runtime.xd"\n11\n',
    'lib/runtime.xd': ('program $grow(t,x) { 0=[x] [t (x||a,b) (a||x) (b||x)] }\n'
                       '20\n$grow(1048576,1)\n21\n'),
}, '10\n20\n', returncode=2, diagnostics=('lib/runtime.xd:3:',), optimize=False)

RECOVERY = Case('main.xd', {
    'main.xd': ('program $add(x,y) { 0=[r] (x||r) (y||r) }\n'
                '$add($add(50,40),9)\n'),
}, '99\n')


def native_engine():
    path = native_executable('d0', variable='D0_CPP_EXE', require_override=True)
    return path if path.is_file() else None


def local_temp(prefix):
    BUILD.mkdir(exist_ok=True)
    return tempfile.TemporaryDirectory(dir=BUILD, prefix=prefix)


def compiler_reference(case, gmp=None):
    with local_temp('service-oracle-') as folder:
        workspace = Path(folder)
        for relative, source in case.files.items():
            target = workspace / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.encode('utf-8'))
        command = [sys.executable, '-B', '-X', 'utf8', '-m', 'compiler', str(workspace / case.entry)]
        if gmp is not None:
            command.extend(('--gmp', str(gmp)))
        if not case.optimize:
            command.append('--no-optimize')
        run = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding='utf-8',
                             timeout=native_timeout(45))
    return run.stdout, diagnostic_text(run.stderr, case.files), run.returncode


def assert_reference(test, case, gmp=None):
    stdout, stderr, code = compiler_reference(case, gmp)
    test.assertEqual(code, case.returncode, stderr)
    test.assertEqual(stdout, case.stdout)
    if case.diagnostics:
        test.assertNotIn('Traceback', stderr)
        for diagnostic in case.diagnostics:
            test.assertIn(diagnostic, stderr)
    else:
        test.assertEqual(stderr, '')
    return stdout, stderr, code


class CompilerReference(unittest.TestCase):
    def test_expression_pid_above_u64_preserves_all_outputs(self):
        definitions = compile_programs(wide_definition())
        expression = compile_expression(WIDE_CALL, definitions, optimize=False, all_outputs=True)
        self.assertGreater(int(expression.to_dict()['pid']), (1 << 64)-1)
        self.assertEqual(len(expression.outputs), WIDE_SIZE)

    def test_diagnostic_paths_only_are_normalized(self):
        expected = 'compiler: lib/broken.xd:2:23: error (main.xd:1:4)\n'
        for root in ('/tmp/source tree/', 'C:\\Temp\\source tree\\', ''):
            path = 'lib\\broken.xd' if root.startswith('C:') else 'lib/broken.xd'
            text = f'compiler: {root}{path}:2:23: error ({root}main.xd:1:4)\n'
            self.assertEqual(diagnostic_text(text, INVALID_IMPORT.files), expected)

    def test_python_reference(self):
        for case in (ORDERED, INVALID_IMPORT, PARTIAL, RECOVERY):
            with self.subTest(case=case.diagnostics or case.entry):
                assert_reference(self, case)

    def test_gmp_reference(self):
        gmp = native_engine()
        if gmp is None:
            self.skipTest('build d0 or set D0_CPP_EXE')
        for case in (ORDERED, INVALID_IMPORT, PARTIAL, RECOVERY):
            with self.subTest(case=case.diagnostics or case.entry):
                assert_reference(self, case, gmp)


def request(port, method, route, payload=None, *, token=TOKEN, key=None):
    headers = {'Accept': 'application/json'}
    if token is not None:
        headers['Authorization'] = 'Bearer ' + token
    if key is not None:
        headers['Idempotency-Key'] = key
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=native_timeout(8))
    try:
        connection.request(method, route, body, headers)
        reply = connection.getresponse()
        raw = reply.read()
        try:
            data = json.loads(raw)
        except (UnicodeDecodeError, ValueError):
            data = raw.decode('utf-8', errors='replace')
        return reply.status, data
    finally:
        connection.close()


@contextlib.contextmanager
def service(database, gmp=None, slots=1):
    with socket.socket() as candidate:
        candidate.bind(('127.0.0.1', 0))
        port = candidate.getsockname()[1]
    command = [sys.executable, '-B', '-X', 'utf8', '-m', 'pid_service', 'serve',
               '--db', str(database), '--slots', str(slots), '--host', '127.0.0.1', '--port', str(port)]
    if gmp is not None:
        command.extend(('--gmp', str(gmp)))
    log = database.with_suffix('.log')
    with log.open('wb') as sink:
        child = start_worker(subprocess.Popen, command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=sink,
                             stderr=subprocess.STDOUT, env=dict(os.environ, PID_SERVICE_TOKEN=TOKEN))
        try:
            until = time.monotonic() + native_timeout(30)
            while child.poll() is None and time.monotonic() < until:
                try:
                    status, _ = request(port, 'GET', '/healthz')
                except (OSError, http.client.HTTPException):
                    pass
                else:
                    if status == 200:
                        break
                time.sleep(.05)
            else:
                raise AssertionError(f'service failed health check (exit {child.poll()}): '
                                     + log.read_text(encoding='utf-8', errors='replace'))
            yield port
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=native_timeout(10))
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=native_timeout(10))


class HttpAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if find_spec('pid_service') is None:
            raise unittest.SkipTest('integration requires the pid_service package')

    def submit(self, port, case, key=None):
        status, ticket = request(port, 'POST', '/v1/jobs', case.request(), key=key)
        self.assertIn(status, SUCCESS, ticket)
        self.assertIsInstance(ticket, dict)
        self.assertIsInstance(ticket.get('id'), str)
        self.assertTrue(ticket['id'])
        self.assertIn(ticket.get('state'), STATES)
        return ticket['id']

    def observe(self, port, identifier):
        status, job = request(port, 'GET', f'/v1/jobs/{quote(identifier, safe="")}')
        self.assertEqual(status, 200, job)
        self.assertIsInstance(job, dict)
        self.assertIn(job.get('state'), STATES)
        return job['state']

    def wait(self, port, identifier):
        until = time.monotonic() + native_timeout(45)
        while time.monotonic() < until:
            state = self.observe(port, identifier)
            if state in TERMINAL:
                return state
            time.sleep(.025)
        self.fail(f'job {identifier} did not reach a terminal state')

    def result(self, port, identifier, case):
        status, result = request(port, 'GET', f'/v1/jobs/{quote(identifier, safe="")}/result')
        self.assertEqual(status, 200, result)
        self.assertIsInstance(result, dict)
        self.assertIsInstance(result.get('stdout'), str)
        self.assertIsInstance(result.get('stderr'), str)
        self.assertIs(type(result.get('returncode')), int)
        # Compare text streams on both Windows and POSIX. Preserve every line,
        # including the trailing newline. Source roots are local staging paths.
        stdout = output_text(result['stdout'])
        stderr = diagnostic_text(result['stderr'], case.files)
        return stdout, stderr, result['returncode']

    def parity(self, gmp):
        cases = (ORDERED, INVALID_IMPORT, PARTIAL, RECOVERY)
        independent = [assert_reference(self, case, gmp) for case in cases]
        with local_temp('service-http-') as folder:
            with service(Path(folder)/'jobs.sqlite', gmp, slots=2) as port:
                # All submissions can be in flight. Job completion order is
                # unspecified, but each script keeps its own output order.
                queued = [self.submit(port, case) for case in cases]
                self.assertEqual(len(set(queued)), len(cases))
                for identifier, case, expected in zip(queued, cases, independent):
                    with self.subTest(job=identifier):
                        self.assertEqual(self.wait(port, identifier), 'failed' if case.returncode else 'succeeded')
                        self.assertEqual(self.result(port, identifier, case), expected)
                followup = self.submit(port, RECOVERY)
                self.assertEqual(self.wait(port, followup), 'succeeded')
                self.assertEqual(self.result(port, followup, RECOVERY), independent[-1])

    def test_python_service_matches_cli_including_partial_output(self):
        self.parity(None)

    def test_gmp_service_matches_cli_including_partial_output(self):
        gmp = native_engine()
        if gmp is None:
            self.skipTest('build d0 or set D0_CPP_EXE')
        self.parity(gmp)

    def test_token_idempotency_and_result_reopen(self):
        with local_temp('service-durable-') as folder:
            database = Path(folder)/'jobs.sqlite'
            key = 'acceptance-persistent-operation'
            with service(database) as port:
                for token in (None, 'invalid-token'):
                    status, result = request(port, 'POST', '/v1/jobs', RECOVERY.request(), token=token)
                    self.assertIn(status, (401, 403), result)
                with ThreadPoolExecutor(max_workers=3) as workers:
                    attempts = [workers.submit(self.submit, port, RECOVERY, key) for _ in range(3)]
                    identifier, *repeats = [attempt.result() for attempt in attempts]
                self.assertEqual(repeats, [identifier, identifier])
                self.assertEqual(self.wait(port, identifier), 'succeeded')
                status, result = request(port, 'GET', f'/v1/jobs/{quote(identifier, safe="")}/result', token=None)
                self.assertIn(status, (401, 403, 404), result)
                self.assertEqual(self.result(port, identifier, RECOVERY), (RECOVERY.stdout, '', 0))
            with service(database) as port:
                self.assertEqual(self.submit(port, RECOVERY, key), identifier)
                self.assertEqual(self.observe(port, identifier), 'succeeded')
                self.assertEqual(self.result(port, identifier, RECOVERY), (RECOVERY.stdout, '', 0))
            with contextlib.closing(sqlite3.connect(database)) as db:
                self.assertEqual(db.execute('PRAGMA quick_check').fetchone(), ('ok',))

    def test_cancellation_leaves_slot_available(self):
        # A finite, bounded-output script gives the cancel request time to
        # race with real compilation and execution without a worker hook.
        statements = ''.join(f'$held = $wide({1000000+i})\n' for i in range(2000))
        case = Case('main.xd', {'main.xd': wide_definition() + statements + '37\n'}, '37\n', optimize=False)
        with local_temp('service-cancel-') as folder:
            with service(Path(folder)/'jobs.sqlite') as port:
                for _ in range(3):
                    identifier = self.submit(port, case)
                    status, response = request(port, 'POST', f'/v1/jobs/{quote(identifier, safe="")}/cancel')
                    self.assertIn(status, (200, 202, 204, 409), response)
                    state = self.wait(port, identifier)
                    if state == 'cancelled':
                        break
                    # Completion and cancellation are allowed to race.
                    self.assertEqual(state, 'succeeded')
                else:
                    self.fail('all candidate jobs finished before cancellation took effect')
                status, response = request(port, 'GET', f'/v1/jobs/{quote(identifier, safe="")}/result')
                self.assertEqual(status, 200, response)
                self.assertIsInstance(response, dict)
                self.assertIsInstance(response.get('stdout'), str)
                self.assertIsInstance(response.get('stderr'), str)
                self.assertIn('returncode', response)
                followup = self.submit(port, RECOVERY)
                self.assertEqual(self.wait(port, followup), 'succeeded')
                self.assertEqual(self.result(port, followup, RECOVERY), (RECOVERY.stdout, '', 0))


if __name__ == '__main__':
    unittest.main()
