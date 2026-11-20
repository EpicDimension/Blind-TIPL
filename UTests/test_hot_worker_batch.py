"""Ordered worker blocks preserve reply and recovery boundaries."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import marshal
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from compiler.backends import (EvaluationError, GmpEvaluator, PythonEvaluator,
                               WorkerExited, WorkerMemoryError)
from console import _BatchOutput, _ManagedSession, _can_read_ahead, _run
from d0 import Pool
from pid_worker import PythonWorker, WorkerOutOfMemory, WorkerStopped
from test_request_budget import require_native
from test_repl import BUILD, METRIC


class PythonBatch(unittest.TestCase):
    def test_first_block_reply_flushes_before_reading_the_second(self):
        out = StringIO()
        with closing(_ManagedSession(None, batch=True)) as session:
            def replies(*_):
                yield '0 7', 0, 0
                self.assertIn('0 7\n', out.getvalue())
                yield '0 11', 0, 0

            with (patch.object(session.worker, 'request_many', side_effect=replies),
                  redirect_stdout(out)):
                session.evaluate_many((('3 4', '3 4'), ('5 6', '5 6')), '2> ', _BatchOutput())
        self.assertIn('0 11\n', out.getvalue())

    def test_stream_without_a_regular_file_never_reads_ahead(self):
        class Stream:
            def __init__(self, out):
                self.out = out
                self.rows = iter(('7\n', '3 4\n', '5 6\n', ''))

            def readline(self, _size=-1):
                row = next(self.rows, '')
                if row == '5 6\n' and '0 7\n' not in self.out.getvalue():
                    raise AssertionError('the preceding reply must be published')
                return row

        out = StringIO()
        source = Stream(out)
        self.assertFalse(_can_read_ahead(source))
        with redirect_stdout(out):
            self.assertEqual(_run(None, source, managed=True), 0)
        self.assertIn('0 11\n', out.getvalue())

    def test_read_ahead_error_flushes_already_available_rows(self):
        class BadFile(StringIO):
            def readline(self, size=-1):
                row = super().readline(size)
                if row == 'bad\n':
                    raise UnicodeError('invalid fixture')
                return row

        out = StringIO()
        with redirect_stdout(out), self.assertRaisesRegex(UnicodeError, 'invalid fixture'):
            _run(None, BadFile('7\n3 4\n5 6\nbad\n'), managed=True)
        self.assertIn('0 7\n', out.getvalue())
        self.assertIn('0 11\n', out.getvalue())

    def test_mixed_transcript_matches_sequential_with_cross_reopen(self):
        BUILD.mkdir(exist_ok=True)
        source = ('0007\n2 0\n01 (4)\nbad input\n(2-4) 1\n0\n0\n7\n'
                  + '\n'.join(f'{n} (3)' for n in range(1, 49)))
        with tempfile.TemporaryDirectory(dir=BUILD, prefix='py-batch-') as folder:
            folder = Path(folder)
            outputs = []
            for name, block_rows in (('scalar', 1), ('blocked', 32)):
                out, error = StringIO(), StringIO()
                path = folder/f'{name}.sqlite'
                with (patch('pid_worker.BLOCK_ROWS', block_rows),
                      redirect_stdout(out), redirect_stderr(error)):
                    self.assertEqual(_run(path, StringIO(source), 'cache.sqlite', managed=True), 0)
                self.assertFalse(error.getvalue())
                outputs.append(['<metric>' if METRIC.fullmatch(line) else line
                                for line in out.getvalue().splitlines()])
                plan = Pool().load(path, programs=(7,)).analyze(7)
                self.assertEqual(plan.evaluate((3, 4), 1 << 96, stop_variable=0).first_zero, 1)
                try:
                    native = require_native()
                except unittest.SkipTest:
                    continue
                program = f'loadselectedlearned 1 7 - "{path}"\nanalyze 7\nevaluatel0 0 8 0 2 3 4\n'
                result = subprocess.run([native, '--batch'], input=program,
                                        capture_output=True, text=True, check=True, timeout=20)
                self.assertIn('"values":[0,7],"steps":1,"terminated":true,"first_zero":1',
                              result.stdout)
            self.assertEqual(*outputs)

    def test_loss_after_confirmed_prefix_skips_affected_row(self):
        with closing(PythonWorker('console', (None, False))) as worker:
            self.assertEqual(worker.call('select', 7)[0], 2)
            first = worker.process
            rows = ((7, '3 4'), (7, '0 12'), (7, '5 9'))
            real_reply = worker._reply
            first_row = True

            def fail_second():
                nonlocal first_row
                if first_row:
                    reply = real_reply()
                    first_row = False
                    first.kill()
                    first.wait(timeout=10)
                    return reply
                if worker.process is first:
                    raise WorkerStopped('lost frame')
                return real_reply()

            with patch.object(worker, '_reply', side_effect=fail_second):
                a, error, b = worker.request_many('evaluate', rows)
            self.assertEqual((a[0], b[0]), ('0 7', '0 14'))
            self.assertIsInstance(error, WorkerStopped)
            self.assertIsNot(worker.process, first)
            saved = worker.call('evaluate', 7, '3 4')
            self.assertEqual(saved[:2], ('0 7', 0))

    def test_actual_block_size_splits_without_replacing_worker(self):
        rows = tuple((7, f'{value} 4') for value in range(1, 9))
        limit = len(marshal.dumps(('block', ('evaluate', rows[:2])), 4))
        with closing(PythonWorker('console', (None, False))) as worker:
            worker.call('select', 7)
            first = worker.process
            with patch('pid_worker.BLOCK_BYTES', limit):
                results = list(worker.request_many('evaluate', rows))
            self.assertEqual([result[0] for result in results],
                             [f'0 {value + 4}' for value in range(1, 9)])
            self.assertIs(worker.process, first)

    def test_oversized_row_keeps_prefix_and_single_frame_limit(self):
        rows = ((7, '3 4'), (7, '0'*300+'5 4'), (7, '0'*90+'6 4'), (7, '8 4'))
        with closing(PythonWorker('console', (None, False))) as worker:
            worker.call('select', 7)
            worker.call('evaluate', 7, '3 4')
            first = worker.process
            with patch('pid_worker.BLOCK_BYTES', 64), patch('pid_worker._FRAME_BYTES', 256):
                before, error, large, after = worker.request_many('evaluate', rows)
            self.assertEqual((before[0], large[0], after[0]), ('0 7', '0 10', '0 12'))
            self.assertIsInstance(error, ValueError)
            self.assertIn('límite de transporte', str(error))
            self.assertIs(worker.process, first)

    def test_closing_after_split_reply_keeps_worker_without_pending_rows(self):
        rows = ((7, '3 4'), (7, '5 6'), (7, '8 9'))
        limit = len(marshal.dumps(('block', ('evaluate', rows[:1])), 4))
        with closing(PythonWorker('console', (None, False))) as worker:
            worker.call('select', 7)
            first = worker.process
            with (patch('pid_worker.BLOCK_BYTES', limit),
                  closing(worker.request_many('evaluate', rows)) as replies):
                self.assertEqual(next(replies)[0], '0 7')
            self.assertIs(worker.process, first)
            self.assertEqual(worker.call('evaluate', 7, '5 6')[0], '0 11')

    def test_python_memory_exit_is_distinct_from_transport_loss(self):
        memory = WorkerOutOfMemory('El trabajador Python se quedó sin memoria.')
        lost = WorkerStopped('lost frame')
        with (PythonEvaluator(isolated=True).session() as engine,
              patch.object(engine, '_get_worker') as get_worker):
            worker = get_worker.return_value
            worker.call.side_effect = (memory, lost)
            with self.assertRaises(WorkerMemoryError) as scalar:
                engine.apply(7, (1, 2))
            self.assertIs(scalar.exception.__cause__, memory)
            with self.assertRaises(WorkerExited):
                engine.apply(7, (3, 4))

            worker.request_many.return_value = (result for result in (memory, lost, (0, 11)))
            failures = list(engine.apply_many(((7, (1, 2)), (7, (3, 4)), (7, (5, 6)))))
            self.assertIsInstance(failures[0], WorkerMemoryError)
            self.assertIsInstance(failures[1], WorkerExited)
            self.assertEqual(failures[2], (0, 11))

    def test_python_apply_many_keeps_per_row_errors_and_varied_states(self):
        with PythonEvaluator(isolated=True).session() as engine:
            requests = [(7, (i, 4)) for i in range(1, 65)] + [(7, (9,)), (7, (5, 12))]
            output = list(engine.apply_many(requests))
            self.assertEqual(output[:64], [(0, i+4) for i in range(1, 65)])
            self.assertIsInstance(output[64], EvaluationError)
            self.assertEqual(output[65], (0, 17))

    def test_invalid_worker_memory_setting_is_reported_once_per_row(self):
        requests = ((7, (1, 2)), (7, (3, 4)), (7, (5, 6)))
        with PythonEvaluator(isolated=True).session() as engine:
            with patch.dict(os.environ, PID_WORKER_MEMORY_MB='invalid'):
                single, = engine.apply_many(requests[:1])
                self.assertIsInstance(single, EvaluationError)
            with closing(engine.apply_many(requests)) as states:
                with patch.dict(os.environ, PID_WORKER_MEMORY_MB='invalid'):
                    for _ in range(2):
                        error = next(states)
                        self.assertIsInstance(error, EvaluationError)
                        self.assertEqual(str(error), str(single))
                with patch.dict(os.environ, PID_WORKER_MEMORY_MB='0'):
                    self.assertEqual(list(states), [(0, 11)])

    def test_invalid_python_worker_state_is_an_error_for_that_row(self):
        requests = ((7, (1, 2)), (7, (3, 4)), (7, (5, 6)))
        with (PythonEvaluator(isolated=True).session() as engine,
              patch.object(engine, '_get_worker') as get_worker):
            worker = get_worker.return_value
            worker.request_many.return_value = (row for row in ((0, 3), (7,), (0, 11)))
            first, error, last = engine.apply_many(requests)
        self.assertEqual((first, last), ((0, 3), (0, 11)))
        self.assertIsInstance(error, EvaluationError)


class GmpBatch(unittest.TestCase):
    def test_apply_many_keeps_prefix_after_native_worker_oom(self):
        with (patch.dict(os.environ, PID_TEST_WORKER_REQUEST='applyl0 0 1 2 99 1',
                         PID_TEST_WORKER_BOUNDARY='before_request'),
              GmpEvaluator(require_native()).session() as engine):
            self.assertEqual(engine.apply(7, (2, 3)), (0, 5))
            before = engine._process
            requests = [(7, (3, 4)), (7, (99, 1)), (7, (12, 8)), (7, (12,))]
            first, error, last, invalid = engine.apply_many(requests)
            self.assertEqual((first, last), ((0, 7), (0, 20)))
            self.assertIsInstance(error, WorkerMemoryError)
            self.assertIsInstance(invalid, EvaluationError)
            self.assertIs(engine._process, before)
            self.assertEqual(engine.apply(7, (13, 5)), (0, 18))

    def test_apply_many_early_close_does_not_leave_pending_lines(self):
        with GmpEvaluator(require_native()).session() as engine:
            with closing(engine.apply_many((7, (i, 4)) for i in range(1, 40))) as states:
                self.assertEqual(next(states), (0, 5))
            self.assertEqual(engine.apply(7, (3, 4)), (0, 7))
