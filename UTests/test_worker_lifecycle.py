"""Exercise the process lifetime independently of evaluator speed."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import closing
from io import BytesIO
import marshal
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from compiler.backends import GmpEvaluator, PythonEvaluator, WorkerMemoryError
from native_test_paths import native_executable, native_timeout
from pid_worker import (MemoryCache, PythonWorker, WorkerOutOfMemory, WorkerStopped,
                        _EXIT_MEMORY, _FrameRejected, _send_start, _write_payload)
from lifetime import start_worker


ROOT = Path(__file__).resolve().parents[1]
IDLE = 'import time; time.sleep(10)'


class WorkerStartup(unittest.TestCase):
    def test_bad_handshake_closes_pipes_and_reaps(self):
        for failure in ('handshake', 'frame', 'pipe', 'interrupt'):
            with self.subTest(failure=failure):
                self._check_bad_start(failure)

    def _check_bad_start(self, failure):
        with (closing(PythonWorker('compiler', (100_000, 1 << 20))) as worker,
              start_worker(subprocess.Popen, [sys.executable, '-B', '-c', IDLE],
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child):
            errors = {'frame': _FrameRejected('bad payload'), 'pipe': OSError('closed pipe'),
                      'interrupt': KeyboardInterrupt()}
            error = errors.get(failure)
            expected = type(error) if failure in ('pipe', 'interrupt') else WorkerStopped
            try:
                with (patch('pid_worker.subprocess.Popen', return_value=child),
                      patch('pid_worker._send_start', side_effect=error),
                      patch('pid_worker._receive', return_value='invalid'),
                      self.assertRaises(expected) as caught):
                    worker._start()
                if failure == 'frame':
                    self.assertIs(caught.exception.__cause__, error)
                elif failure in ('pipe', 'interrupt'):
                    self.assertIs(caught.exception, error)
                self.assertIsNone(worker.process)
                self.assertIsNotNone(child.poll())
                self.assertTrue(child.stdin.closed)
                self.assertTrue(child.stdout.closed)
            finally:
                if child.poll() is None:
                    child.kill()

    def test_gmp_shutdown_reaps_child_that_ignores_eof(self):
        process = start_worker(subprocess.Popen, [sys.executable, '-B', '-c', IDLE],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        # Keep the evaluation transport independent of the simulated shutdown hang.
        with patch('compiler.backends.subprocess.Popen', return_value=process):
            with patch.object(GmpEvaluator, '_request', return_value={'compilerwire': 1}):
                engine = GmpEvaluator('mock-gmp')
                engine._start()
            started = monotonic()
            engine._close()
        self.assertLess(monotonic()-started, 6)
        self.assertIsNotNone(process.poll())
        self.assertTrue(process.stdin.closed)
        self.assertTrue(process.stdout.closed)
        self.assertTrue(process.stderr.closed)

    def test_memory_exit_during_handshake_keeps_its_diagnostic(self):
        script = 'import os, sys; sys.stdin.buffer.read(1); os._exit(71)'

        for during_write in (False, True):
            with (self.subTest(during_write=during_write),
                  closing(PythonWorker('compiler', (100_000, 1 << 20))) as worker,
                  start_worker(subprocess.Popen, [sys.executable, '-B', '-c', script],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child):
                def begin(stream, *_):
                    stream.write(b'!')
                    stream.flush()
                    if during_write:
                        child.wait(timeout=5)
                        stream.write(b'!')
                        stream.flush()

                with (patch('pid_worker.subprocess.Popen', return_value=child),
                      patch('pid_worker._send_start', side_effect=begin),
                      self.assertRaisesRegex(WorkerOutOfMemory, 'quedó sin memoria')):
                    worker._start()

    def test_failed_child_setup_exits_with_memory_status_before_ready(self):
        script = '''
from unittest.mock import patch
from pid_worker import _main

with patch('compiler.backends._CompilerWorker', side_effect=MemoryError):
    _main('compiler')
'''
        with closing(MemoryCache()) as cache:
            wire = BytesIO()
            _send_start(wire, (100_000, 1 << 20), cache, ())
        result = subprocess.run(
            [sys.executable, '-B', '-c', script], input=wire.getvalue(),
            capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, _EXIT_MEMORY, result.stderr)
        self.assertEqual(result.stdout, b'')

    def test_timed_out_handshake_retries_the_unsent_rows(self):
        real_launch = subprocess.Popen
        children = []
        with closing(PythonWorker('compiler', (100_000, 1 << 20), timeout=0.1)) as worker:
            def launch(args, **options):
                if not children:
                    args = [args[0], '-B', '-c', IDLE]
                else:
                    worker._timeout = 10
                child = real_launch(args, **options)
                children.append(child)
                return child

            rows = ((7, (1, 2)), (7, (3, 4)))
            with patch('pid_worker.subprocess.Popen', side_effect=launch):
                self.assertEqual(list(worker.request_many('apply', rows)), [(0, 3), (0, 7)])
            failed, active = children
            self.assertIsNotNone(failed.poll())
            self.assertTrue(failed.stdout.closed)
            self.assertIs(worker.process, active)

    def test_second_start_failure_is_assigned_to_one_row(self):
        real_launch = subprocess.Popen
        attempts = 0

        def launch(*args, **options):
            nonlocal attempts
            attempts += 1
            if attempts <= 2:
                raise OSError('cannot spawn worker')
            return real_launch(*args, **options)

        rows = ((7, (1, 2)), (7, (3, 4)), (7, (5, 6)))
        with (closing(PythonWorker('compiler', (100_000, 1 << 20))) as worker,
              patch('pid_worker.subprocess.Popen', side_effect=launch)):
            failed, *remainder = worker.request_many('apply', rows)
            self.assertIsInstance(failed, WorkerStopped)
            self.assertEqual(remainder, [(0, 7), (0, 11)])
            self.assertEqual(attempts, 3)

    def test_cancelled_handshake_does_not_start_another_child(self):
        rows = ((7, (1, 2)), (7, (3, 4)))
        with (closing(PythonWorker('compiler', (100_000, 1 << 20))) as worker,
              patch.object(PythonWorker, '_start', side_effect=WorkerStopped('cancelled')) as start,
              closing(worker.request_many('apply', rows, lambda: True)) as results):
            self.assertIsInstance(next(results), WorkerStopped)
            start.assert_called_once_with()

    def test_lost_write_can_be_committed_and_is_never_replayed(self):
        rows = ((7, (1, 2)), (7, (3, 4)), (7, (5, 6)))
        sent = []

        def write(stream, data):
            message = marshal.loads(data)
            _write_payload(stream, data)
            if message[0] == 'block':
                sent.append(message[1][1])
                if len(sent) == 1:
                    raise OSError('write confirmation lost')

        with (closing(PythonWorker('compiler', (100_000, 1 << 20))) as worker,
              patch('pid_worker._write_payload', side_effect=write)):
            failed, *remainder = worker.request_many('apply', rows)
            self.assertIsInstance(failed, WorkerStopped)
            self.assertEqual(remainder, [(0, 7), (0, 11)])
            self.assertEqual(sent, [rows, rows[1:]])


@unittest.skipUnless(os.name == 'nt', 'Windows Job Objects required')
class WindowsWorkerOwnership(unittest.TestCase):
    def test_managed_python_pid_preserves_interpreter_and_environment(self):
        script = ('import os, sys; print(os.getpid()); print(sys.executable); '
                  'print(sys.prefix); print(sys._base_executable)')
        with start_worker(subprocess.Popen, [sys.executable, '-B', '-X', 'utf8', '-c', script],
                          stdout=subprocess.PIPE, env=os.environ.copy()) as process:
            output, _ = process.communicate(timeout=native_timeout(10))
            self.assertEqual(process.returncode, 0)
        pid, executable, prefix, base = output.decode('utf-8').splitlines()
        self.assertEqual(int(pid), process.pid)
        self.assertEqual(executable, sys.executable)
        self.assertEqual(prefix, sys.prefix)
        self.assertEqual(base, sys._base_executable)

    def test_real_memory_limit_preserves_confirmed_state(self):
        with (patch.dict(os.environ, PID_WORKER_MEMORY_MB='96'),
              PythonEvaluator(isolated=True, max_bits=None, max_instructions=None).session() as engine):
            pid = 22512575
            self.assertEqual(engine.apply(pid, (5, 1, 0, 0)), (0, 32, 0, 0))
            worker = engine._worker
            before = worker.cache.connection.execute('SELECT count(*) FROM d0_entries').fetchone()
            first = worker.process
            with self.assertRaisesRegex(WorkerMemoryError, 'se quedó sin memoria'):
                engine.apply(pid, (950_000_000, 1, 0, 0))
            self.assertEqual(worker.cache.connection.execute('SELECT count(*) FROM d0_entries').fetchone(), before)
            self.assertEqual(engine.apply(pid, (5, 1, 0, 0)), (0, 32, 0, 0))
            self.assertIsNot(worker.process, first)

    def test_parent_exit_stops_busy_child(self):
        for nested in (False, True):
            for memory in (0, 128):
                with self.subTest(nested=nested, memory=memory):
                    self._check_parent_exit(nested, memory)

    def _check_parent_exit(self, nested, memory):
        import _winapi
        from ctypes import WinDLL
        from ctypes.wintypes import BOOL, HANDLE, LPCWSTR, LPVOID

        kernel = WinDLL('kernel32', use_last_error=True)
        create_job = kernel.CreateJobObjectW
        create_job.argtypes = (LPVOID, LPCWSTR)
        create_job.restype = HANDLE
        assign = kernel.AssignProcessToJobObject
        assign.argtypes = (HANDLE, HANDLE)
        assign.restype = BOOL

        code = r'''
import os
from pathlib import Path
import subprocess
import sys
from time import sleep
from unittest.mock import patch
from pid_worker import PythonWorker

assert sys.stdin.buffer.read(1) == b'!'
implementation = subprocess.Popen
def launch(args, **kwargs):
    # Keep the actual ready handshake and platform startup code, then wait
    # without relying on EOF or the grandparent holding worker pipes open.
    fixture = (
        'from pid_worker import _send; import sys, time; '
        '_send(sys.stdout.buffer, "ready"); time.sleep(30)'
    )
    child = implementation([args[0], '-B', '-c', fixture], **kwargs)
    Path(sys.argv[1] + '.started').write_text(str(child.pid), encoding='ascii')
    return child
with patch('pid_worker.subprocess.Popen', side_effect=launch):
    worker = PythonWorker('compiler', (100_000, 1 << 20))
    worker._start()
Path(sys.argv[1]).write_text('ready', encoding='ascii')
sleep(30)
'''
        with TemporaryDirectory() as folder:
            marker = Path(folder, 'worker')
            env = dict(os.environ, PID_WORKER_MEMORY_MB=str(memory))
            job = worker = None
            with start_worker(subprocess.Popen, [sys.executable, '-B', '-c', code, marker], cwd=ROOT,
                              env=env, stdin=subprocess.PIPE) as parent:
                try:
                    if nested:
                        job = create_job(None, None)
                        self.assertTrue(job)
                        self.assertTrue(assign(job, int(parent._handle)))
                    parent.stdin.write(b'!')
                    parent.stdin.flush()
                    launched = marker.with_suffix('.started')
                    deadline = monotonic()+15
                    while not marker.exists() and parent.poll() is None and monotonic() < deadline:
                        sleep(0.01)
                    if launched.exists():
                        pid = int(launched.read_text(encoding='ascii'))
                        worker = _winapi.OpenProcess(_winapi.SYNCHRONIZE | 1, False, pid)
                    self.assertTrue(marker.exists(), 'worker handshake did not finish')
                    self.assertIsNotNone(worker)
                    self.assertEqual(_winapi.WaitForSingleObject(worker, 0), _winapi.WAIT_TIMEOUT)
                    parent.kill()
                    parent.wait(timeout=5)
                    self.assertEqual(_winapi.WaitForSingleObject(worker, 1500), _winapi.WAIT_OBJECT_0)
                finally:
                    if parent.poll() is None:
                        parent.kill()
                    if worker:
                        if _winapi.WaitForSingleObject(worker, 0) == _winapi.WAIT_TIMEOUT:
                            _winapi.TerminateProcess(worker, 1)
                        _winapi.CloseHandle(worker)
                    if job:
                        _winapi.CloseHandle(job)


@unittest.skipUnless(sys.platform == 'linux', 'Linux worker ownership required')
class LinuxWorkerOwnership(unittest.TestCase):
    @staticmethod
    def _state(pid):
        try:
            state = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0]
        except (FileNotFoundError, ProcessLookupError):
            return None
        return None if state in ('Z', 'X') else state

    def _assert_owner_exit(self, parent, worker):
        self.assertIsNotNone(self._state(worker))
        parent.kill()
        parent.wait(timeout=5)
        deadline = monotonic()+3
        try:
            while self._state(worker) and monotonic() < deadline:
                sleep(0.01)
            self.assertIsNone(self._state(worker), 'worker survived its supervisor')
        finally:
            if self._state(worker):
                try:
                    os.kill(worker, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def _read_until(self, pipe, marker):
        from select import select

        deadline = monotonic()+native_timeout(5)
        data = b''
        while marker not in data:
            remaining = deadline-monotonic()
            if remaining <= 0 or not select([pipe], [], [], remaining)[0]:
                self.fail(f'worker did not reach {marker!r}: {data[-512:]!r}')
            part = os.read(pipe.fileno(), 4096)
            if not part:
                self.fail(f'worker exited before {marker!r}: {data[-512:]!r}')
            data += part
        return data

    def test_python_parent_exit_stops_idle_and_busy_workers(self):
        code = r'''
import os, subprocess, sys
from unittest.mock import patch
from pid_worker import PythonWorker, _send

real_popen = subprocess.Popen
busy = sys.argv[1] == 'busy'
fixture = r"""
import signal, sys
from pid_worker import _read_cache, _receive, _send
from lifetime import watch_parent
watch_parent(int(sys.argv[1]))
source, output = sys.stdin.buffer, sys.stdout.buffer
_, _, _, kind, size = _receive(source)
_read_cache(source, kind, size)
_send(output, 'ready')
_receive(source)
_send(output, 'busy')
signal.pause()
"""
def launch(args, **options):
    return real_popen([sys.executable, '-B', '-c', fixture, args[-1]], **options)
with patch('pid_worker.subprocess.Popen', side_effect=launch if busy else real_popen):
    worker = PythonWorker('compiler', (100_000, 1 << 20))
    worker._start()
if busy:
    from pid_worker import _receive
    _send(worker.process.stdin, ('test', ()))
    assert _receive(worker.process.stdout) == 'busy'
print(worker.process.pid, flush=True)
import signal
signal.pause()
'''
        for mode in ('idle', 'busy'):
            with self.subTest(mode=mode), subprocess.Popen(
                [sys.executable, '-B', '-c', code, mode], cwd=ROOT,
                stdout=subprocess.PIPE,
            ) as parent:
                try:
                    worker = int(self._read_until(parent.stdout, b'\n').splitlines()[0])
                    self._assert_owner_exit(parent, worker)
                finally:
                    if parent.poll() is None:
                        parent.kill()

    def test_python_start_rejects_already_dead_parent(self):
        completed = subprocess.run(
            [sys.executable, '-B', str(ROOT/'pid_worker.py'), 'compiler', '0'],
            input=b'', capture_output=True, timeout=5,
        )
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(completed.stdout, b'')

    def test_python_ownership_outlives_the_calling_thread(self):
        from concurrent.futures import ThreadPoolExecutor

        with closing(PythonWorker('compiler', (100_000, 1 << 20))) as worker:
            with ThreadPoolExecutor(max_workers=1) as creator:
                creator.submit(worker._start).result(timeout=10)
            process = worker.process
            self.assertEqual(worker.call('apply', 7, (3, 1)), (0, 4))
            self.assertIs(worker.process, process)

    def test_native_parent_exit_and_unrelated_pipe(self):
        from fcntl import F_DUPFD_CLOEXEC, fcntl

        native = native_executable('d0', variable='D0_CPP_EXE', require_override=True)
        if not native.is_file():
            self.skipTest('compile d0 or set D0_CPP_EXE')
        read_fd, write_fd = os.pipe()
        try:
            foreign = fcntl(write_fd, F_DUPFD_CLOEXEC, 64)
        finally:
            os.close(read_fd)
            os.close(write_fd)
        try:
            for busy in (False, True):
                with self.subTest(busy=busy), subprocess.Popen(
                    ['launch-name-outside-path', '--interactive'], executable=native, cwd=ROOT,
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, pass_fds=(foreign,),
                ) as parent:
                    try:
                        parent.stdin.write(b'7\n')
                        parent.stdin.flush()
                        self._read_until(parent.stdout, b'2> ')
                        children = Path(f'/proc/{parent.pid}/task/{parent.pid}/children')
                        worker, = map(int, children.read_text().split())
                        self.assertFalse(Path(f'/proc/{worker}/fd/{foreign}').exists())
                        if busy:
                            parent.stdin.write(b'1-10000000 1\n')
                            parent.stdin.flush()
                            self._read_until(parent.stdout, b'0 2\n')
                        self._assert_owner_exit(parent, worker)
                    finally:
                        if parent.poll() is None:
                            parent.kill()
        finally:
            os.close(foreign)
