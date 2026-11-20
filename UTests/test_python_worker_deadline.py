"""Check Python worker deadlines with partial frames and deterministic pipes."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import closing
from io import BytesIO
from threading import Event, TIMEOUT_MAX
import unittest
from unittest.mock import patch

from pid_worker import (
    PythonWorker, WorkerStopped, _SIZE, _compact_packet, _compact_request,
    _read_cache, _receive, _send,
)
from lifetime import WorkerIOTimeout, ipc_deadline


_OPTIONS = (10_000, 1 << 20)
_PARTIAL_REPLY = _SIZE.pack(20) + b'('


def _wire(*messages):
    stream = BytesIO()
    for message in messages:
        _send(stream, message)
    return stream.getvalue()


class _Pipe(BytesIO):
    def __init__(self, data, stopped, *, stall=False):
        super().__init__(data)
        self.stopped = stopped
        self.stall = stall
        self.sent = None

    def read(self, size=-1):
        data = super().read(size)
        if self.stall and 0 <= len(data) < size and not self.stopped.wait(10):
            raise AssertionError('worker was never interrupted during a partial frame')
        return data

    def close(self):
        if not self.closed:
            self.sent = self.getvalue()
        super().close()


class _Worker:
    pid = 1

    def __init__(self, response, *, stall=False):
        self.stopped = Event()
        self.stdin = _Pipe(b'', self.stopped)
        self.stdout = _Pipe(response, self.stopped, stall=stall)
        self.returncode = None

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -1
        self.stopped.set()

    def wait(self, *, timeout):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def requests(self):
        return BytesIO(self.stdin.sent if self.stdin.closed else self.stdin.getvalue())


class PythonWorkerDeadline(unittest.TestCase):
    def setUp(self):
        with_owner = patch('pid_worker._own_worker_windows', return_value=None)
        with_owner.start()
        self.addCleanup(with_owner.stop)

    def test_keyboard_interrupt_survives_an_expired_deadline(self):
        worker = _Worker(b'')
        with patch('lifetime.Timer') as timer:
            with self.assertRaises(KeyboardInterrupt):
                with ipc_deadline(worker, 1):
                    expire = timer.call_args.args[1]
                    expire()
                    raise KeyboardInterrupt
            timer.return_value.cancel.assert_called_once_with()
            timer.return_value.join.assert_called_once_with()
        self.assertEqual(worker.poll(), -1)

    def test_handshake_timeout_reaps_and_next_request_starts_again(self):
        stalled = _Worker(_PARTIAL_REPLY, stall=True)
        healthy = _Worker(_wire('ready') + _compact_packet((0, 5)))
        with (closing(PythonWorker('compiler', _OPTIONS, timeout=0.5)) as worker,
              patch('pid_worker.start_worker', side_effect=(stalled, healthy))):
            with self.assertRaisesRegex(WorkerStopped, 'plazo') as failure:
                worker.call('apply', 7, (2, 3))
            self.assertIsInstance(failure.exception.__cause__, WorkerIOTimeout)
            self.assertIsNone(worker.process)
            self.assertEqual(stalled.poll(), -1)
            self.assertTrue(stalled.stdin.closed and stalled.stdout.closed)
            self.assertEqual(worker.call('apply', 7, (2, 3)), (0, 5))
            self.assertIs(worker.process, healthy)
        with stalled.requests() as requests:
            self.assertEqual(_receive(requests), (_OPTIONS, (), (), 'empty', 0))
            self.assertEqual(requests.read(), b'')

    def test_block_timeout_keeps_confirmed_recovery_and_skips_pending_row(self):
        rows = ((7, (1, 3)), (7, (2, 3)), (7, (3, 3)))
        statements = [('CREATE TABLE observed (value INTEGER)', ()),
                      ('INSERT INTO observed VALUES (?)', (4,))]
        stalled = _Worker(_wire('ready', (True, (0, 4), statements, None, None))
                          + _PARTIAL_REPLY, stall=True)
        healthy = _Worker(_wire('ready', (True, (0, 6), [], None, None)))
        with (closing(PythonWorker('compiler', _OPTIONS, timeout=0.5)) as worker,
              patch('pid_worker.start_worker', side_effect=(stalled, healthy))):
            prefix, lost, suffix = worker.request_many('apply', rows)
            self.assertEqual((prefix, suffix), ((0, 4), (0, 6)))
            self.assertIsInstance(lost, WorkerStopped)
            self.assertIn('plazo', str(lost))
            self.assertEqual(stalled.poll(), -1)
            self.assertIs(worker.process, healthy)
        with stalled.requests() as requests:
            self.assertEqual(_receive(requests)[3], 'empty')
            self.assertEqual(_receive(requests), ('block', ('apply', rows)))
            self.assertEqual(requests.read(), b'')
        with healthy.requests() as requests:
            options, debt, recent, kind, size = _receive(requests)
            self.assertEqual((options, debt, recent), (_OPTIONS, (), (7,)))
            with closing(_read_cache(requests, kind, size)) as memory:
                self.assertEqual(memory.connection.execute('SELECT value FROM observed').fetchall(),
                                 [(4,)])
            self.assertEqual(_receive(requests), ('block', ('apply', rows[2:])))
            self.assertEqual(requests.read(), b'')

    def test_streaming_timeout_keeps_preceding_response(self):
        stalled = _Worker(_wire('ready', (False, 4, [], None, None))
                          + _PARTIAL_REPLY, stall=True)
        with (closing(PythonWorker('console', (None, False), timeout=0.5)) as worker,
              patch('pid_worker.start_worker', return_value=stalled),
              closing(worker.request('evaluate', 7, '1-3 3')) as replies):
            self.assertEqual(next(replies), 4)
            with self.assertRaisesRegex(WorkerStopped, 'plazo') as failure:
                next(replies)
            self.assertIsInstance(failure.exception.__cause__, WorkerIOTimeout)
            self.assertIsNone(worker.process)
            self.assertEqual(stalled.poll(), -1)

    def test_request_timeout_includes_blocked_send(self):
        stalled = _Worker(_wire('ready'))
        with (closing(PythonWorker('compiler', _OPTIONS, timeout=0.5)) as worker,
              patch('pid_worker.start_worker', return_value=stalled)):
            worker._start()

            def pending_flush():
                self.assertTrue(stalled.stopped.wait(10), 'no deadline for the blocked send')
                raise BrokenPipeError

            with (patch.object(stalled.stdin, 'flush', side_effect=pending_flush),
                  self.assertRaisesRegex(WorkerStopped, 'plazo') as failure):
                worker.call('apply', 7, (2, 3))
            self.assertIsInstance(failure.exception.__cause__, WorkerIOTimeout)
            self.assertIsNone(worker.process)
            self.assertEqual(stalled.poll(), -1)

    def test_default_exchange_has_no_timer(self):
        healthy = _Worker(_wire('ready') + _compact_packet((0, 5)))
        with (closing(PythonWorker('compiler', _OPTIONS)) as worker,
              patch('pid_worker.start_worker', return_value=healthy),
              patch('pid_worker.ipc_deadline', side_effect=AssertionError('unexpected timer'))):
            self.assertEqual(worker.call('apply', 7, (2, 3)), (0, 5))
        with healthy.requests() as requests:
            self.assertEqual(_receive(requests)[3], 'empty')
            _, args = _receive(requests, _compact_request)
            self.assertEqual(args, (7, (2, 3)))

    def test_invalid_deadline(self):
        for timeout in (0, -1, float('nan'), float('inf'), TIMEOUT_MAX*2, True, '1'):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                PythonWorker('compiler', _OPTIONS, timeout=timeout)
