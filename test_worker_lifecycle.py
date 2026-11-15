"""Exercise the process lifetime independently of evaluator speed."""

from contextlib import closing
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from compiler.backends import GmpEvaluator, PythonEvaluator, WorkerExited
from pid_worker import PythonWorker, WorkerStopped, _FrameRejected


ROOT = Path(__file__).resolve().parent
IDLE = 'import time; time.sleep(10)'


class WorkerStartup(unittest.TestCase):
    def test_bad_handshake_closes_pipes_and_reaps(self):
        for failure in ('handshake', 'frame', 'pipe', 'interrupt'):
            with self.subTest(failure=failure):
                self._check_bad_start(failure)

    def _check_bad_start(self, failure):
        with (closing(PythonWorker('compiler', (100_000, 1 << 20))) as worker,
              subprocess.Popen([sys.executable, '-B', '-c', IDLE],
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
        process = subprocess.Popen([sys.executable, '-B', '-c', IDLE],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE)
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

        def begin(stream, *_):
            stream.write(b'!')
            stream.flush()

        with (closing(PythonWorker('compiler', (100_000, 1 << 20))) as worker,
              subprocess.Popen([sys.executable, '-B', '-c', script],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child,
              patch('pid_worker.subprocess.Popen', return_value=child),
              patch('pid_worker._send_start', side_effect=begin),
              self.assertRaisesRegex(WorkerStopped, 'quedó sin memoria')):
            worker._start()


@unittest.skipUnless(os.name == 'nt', 'Windows Job Objects required')
class WindowsWorkerOwnership(unittest.TestCase):
    def test_real_memory_limit_preserves_confirmed_state(self):
        with (patch.dict(os.environ, PID_WORKER_MEMORY_MB='96'),
              PythonEvaluator(isolated=True, max_bits=None, max_instructions=None).session() as engine):
            pid = 22512575
            self.assertEqual(engine.apply(pid, (5, 1, 0, 0)), (0, 32, 0, 0))
            worker = engine._worker
            before = worker.cache.connection.execute('SELECT count(*) FROM d0_entries').fetchone()
            first = worker.process
            with self.assertRaisesRegex(WorkerExited, 'se quedó sin memoria'):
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
    child = implementation([sys.executable, '-B', '-c', fixture], **kwargs)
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
            with subprocess.Popen([sys.executable, '-B', '-c', code, marker], cwd=ROOT,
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
