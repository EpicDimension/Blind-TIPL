"""Exercise worker loss independently of host memory and native build profiles."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import closing, contextmanager, redirect_stdout
from importlib.util import find_spec
from io import BytesIO, StringIO
from pathlib import Path
import os
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from compiler.backends import (EvaluationError, GmpEvaluator, PythonEvaluator,
                               WorkerExited, WorkerMemoryError)
from d0 import Pool
from d0_sqlite import load
from pid_worker import CacheWrites, MemoryCache, PythonWorker, WorkerStopped
from test_request_budget import require_native


BUILD = Path(__file__).resolve().parents[1] / 'build'


def stop(worker):
    process = worker.process
    process.kill()
    process.wait()
    return process


@contextmanager
def at_cache_capacity(worker):
    from pid_worker import _receive, _send_start

    connection = worker.cache.connection
    page_size, = connection.execute('PRAGMA page_size').fetchone()
    page_count, = connection.execute('PRAGMA page_count').fetchone()
    worker.drop()
    code = ("import sys; import pid_worker as w; "
            "w._CACHE_BYTES=int(sys.argv[2]); w._main(sys.argv[1])")

    def start():
        process = worker.process = subprocess.Popen(
            (sys.executable, '-B', '-c', code, worker.service, str(page_count*page_size)),
            cwd=Path(__file__).resolve().parents[1], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        _send_start(process.stdin, worker.options, worker.cache, tuple(worker.pending_disk), worker._recent)
        if _receive(process.stdout) != 'ready':
            raise AssertionError('bounded recovery worker did not start')

    with patch.object(worker, '_start', side_effect=start):
        yield page_size


class PythonRecovery(unittest.TestCase):
    def test_compiler_uses_its_own_aggregate_numeric_budget(self):
        from compiler.backends import _CompilerWorker
        from d0_small_power import _AGGREGATE_BITS, numeric_budget

        with (closing(CacheWrites()) as memory,
              PythonEvaluator(max_bits=8, isolated=False).session() as local,
              numeric_budget(8, aggregate_bits=2)):
            handler = _CompilerWorker((100_000, 8), memory)
            for evaluate in (local.apply, handler.apply):
                with self.subTest(evaluate=evaluate):
                    self.assertEqual(evaluate(7, (3, 4)), (0, 7))
                    with self.assertRaises(EvaluationError):
                        evaluate(7, (255, 1))
                    self.assertEqual(_AGGREGATE_BITS.get(), 2)

    def test_compiler_unary_wire_distinguishes_cache_changes_and_wide_results(self):
        from compiler.backends import _CompilerWorker
        from pid_worker import (_COMPACT_APPLY, _COMPACT_FLAG, _compact_response,
                                _receive, _run_request)

        with closing(CacheWrites()) as memory, closing(MemoryCache()) as supervisor:
            handler = _CompilerWorker((100_000, 1 << 20), memory)
            maximum = (1 << 64)-1
            rows = (
                ((3, 4), (0, 7), False, True),
                ((2, 5), (0, 7), True, False),
                ((maximum, 1), (0, 1 << 64), False, False),
                ((6, 1), (0, 7), True, False),
            )
            for inputs, expected, compact, dirty in rows:
                with (self.subTest(inputs=inputs), BytesIO() as wire,
                      patch.object(handler, 'apply', wraps=handler.apply) as apply):
                    _run_request('compiler', handler, memory, wire, _COMPACT_APPLY, (7, inputs))
                    apply.assert_called_once_with(7, inputs)
                    wire.seek(0)
                    size = int.from_bytes(wire.read(4), 'little')
                    self.assertEqual(bool(size & _COMPACT_FLAG), compact)
                    wire.seek(0)
                    final, state, statements, debt, error = _receive(wire, _compact_response)
                    self.assertEqual((final, state, debt, error), (True, expected, None, None))
                    self.assertEqual(bool(statements), dirty)
                    if dirty:
                        supervisor.apply(statements)

            with closing(CacheWrites(supervisor.snapshot())) as cache:
                plan = load(None, _memory=cache, programs=[7]).analyze(7)
                self.assertEqual(plan.apply((3, 4)), (0, 7))
                self.assertIn(3, plan.parts[0].word.prepared.support.nodes)

    def test_compiler_evaluates_both_sides_of_unary_wire_limits(self):
        from pid import encode

        maximum = (1 << 64)-1
        wide_pid, _ = encode((((0,), (), ()),)*21)
        width_eight, _ = encode(tuple(((i,), (), ()) for i in range(8)))
        width_nine, _ = encode(tuple(((i,), (), ()) for i in range(9)))
        with PythonEvaluator(isolated=True).session() as evaluator:
            self.assertEqual(evaluator.apply(7, (maximum, 0)), (0, maximum))
            worker = evaluator._worker
            process = worker.process
            with patch.object(worker, '_reply', wraps=worker._reply) as reply:
                for pid, values, expected, compact in (
                    (7, (maximum, 0), (0, maximum), True),
                    (7, (maximum, 1), (0, 1 << 64), True),
                    (7, (1 << 64, 0), (0, 1 << 64), False),
                    (width_eight, (1,)*8, (0,)*8, True),
                    (width_nine, (1,)*9, (0,)*9, False),
                    (wide_pid, (1,), (0,), False),
                ):
                    with self.subTest(pid=pid, values=values):
                        self.assertEqual(evaluator.apply(pid, values), expected)
                        if compact:
                            reply.assert_called_with(compact=True)
                        else:
                            reply.assert_called_with()
                with self.assertRaisesRegex(EvaluationError, 'wrong input width'):
                    evaluator.apply(7, ())
            self.assertIs(worker.process, process)

    def test_compiler_worker_limits_apply_to_unary_and_marshalled_calls(self):
        from pid import encode

        long_pid, _ = encode((((0,), (), ()),)*4)
        wide_pid, _ = encode((((0,), (), ()),)*21)
        with PythonEvaluator(isolated=True, max_instructions=3, max_bits=16).session() as evaluator:
            self.assertEqual(evaluator.apply(7, (3, 4)), (0, 7))
            process = evaluator._worker.process
            for pid in (long_pid, wide_pid):
                with self.assertRaisesRegex(EvaluationError, 'instruction limit exceeded'):
                    evaluator.apply(pid, (1,))
            with self.assertRaisesRegex(EvaluationError, 'presupuesto|limite numerico'):
                evaluator.apply(7, (65535, 1))
            self.assertEqual(evaluator.apply(7, (8, 9)), (0, 17))
            self.assertIs(evaluator._worker.process, process)

    def test_compiler_attributes_execution_errors_once_in_unary_and_batch(self):
        from pid import encode

        pid, _ = encode((((0,), (), ()),)*4)
        message = 'Python: instruction limit exceeded'
        for isolated in (False, True):
            with (self.subTest(isolated=isolated),
                  PythonEvaluator(isolated=isolated, max_instructions=3).session() as engine):
                with self.assertRaises(EvaluationError) as caught:
                    engine.apply(pid, (1,))
                self.assertEqual(str(caught.exception), message)
                rows = list(engine.apply_many(((pid, (1,)), (7, (3, 4)), (pid, (2,)))))
                self.assertIsInstance(rows[0], EvaluationError)
                self.assertEqual(str(rows[0]), message)
                self.assertEqual(rows[1], (0, 7))
                self.assertIsInstance(rows[2], EvaluationError)
                self.assertEqual(str(rows[2]), message)

    def test_compact_framing_rejects_invalid_length_and_truncated_payload(self):
        from pid_worker import _COMPACT_FLAG, _SIZE, _compact_request, _compact_response, _receive

        for decode, size, data in (
            (None, 8, b'\x00'*8),
            (_compact_request, 8, b'\x00'*7),
            (_compact_request, 8, b'\x00'*8),
            (_compact_request, 7, b'\x00'*7),
            (_compact_request, 80, b'\x00'*80),
            (_compact_response, 72, b'\x00'*72),
        ):
            with (self.subTest(decode=decode, size=size), self.assertRaises(WorkerStopped),
                  BytesIO(_SIZE.pack(_COMPACT_FLAG | size)+data) as wire):
                _receive(wire, decode)

    def test_children_default_to_one_blas_thread_without_overwriting_user_settings(self):
        from pid_worker import _child_environment

        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(_child_environment()['OPENBLAS_NUM_THREADS'], '1')
            self.assertNotIn('OPENBLAS_NUM_THREADS', os.environ)
        with patch.dict(os.environ, {'OMP_NUM_THREADS': '4', 'OPENBLAS_NUM_THREADS': '2'}, clear=True):
            self.assertEqual(_child_environment(), dict(os.environ))
        with patch.dict(os.environ, {'GOTO_NUM_THREADS': '3', 'MKL_NUM_THREADS': '2'}, clear=True):
            environment = _child_environment()
            self.assertNotIn('OPENBLAS_NUM_THREADS', environment)
            self.assertEqual(environment['MKL_NUM_THREADS'], '2')

    def test_lazy_memory_and_streamed_snapshots(self):
        from pid_worker import _read_cache, _receive, _send_start

        blob = bytes(range(256))*512
        with closing(MemoryCache()) as origin:
            self.assertIsNone(origin._connection)
            origin.apply([])
            self.assertIsNone(origin._connection)
            origin.apply([('CREATE TABLE fixture(id INTEGER PRIMARY KEY,value BLOB)', ()),
                          ('INSERT INTO fixture VALUES(?,?)', (1, blob))])
            for mode in ('sql', 'pages'):
                if mode == 'pages' and origin._pages() is None:
                    continue  # Some supported SQLite builds lack serialization.
                with self.subTest(mode=mode):
                    wire = BytesIO()
                    if mode == 'sql':
                        with patch.object(origin, '_pages', return_value=None):
                            _send_start(wire, (None, False), origin, ())
                    else:
                        _send_start(wire, (None, False), origin, ())
                    end = wire.tell()
                    wire.seek(0)
                    options, debt, recent, kind, size = _receive(wire)
                    self.assertEqual((options, debt, recent, kind), ((None, False), (), (), mode))
                    offset = wire.tell()
                    with closing(_read_cache(wire, kind, size)) as received:
                        self.assertEqual(received.connection.execute('SELECT value FROM fixture').fetchone(), (blob,))
                        self.assertEqual(received.take(), [])
                    short = BytesIO(wire.getvalue()[offset:end-1])
                    with self.assertRaises(WorkerStopped):
                        _read_cache(short, kind, size)

    def test_hot_evaluation_skips_file_identity_but_exit_repairs_replacement(self):
        from console import _ConsoleWorker
        from d0_sqlite import _database_identity

        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD, prefix='worker-hot-') as folder:
            path = Path(folder)/'original.sqlite'
            with closing(CacheWrites(None)) as memory:
                console = _ConsoleWorker((str(path), False), memory, set())
                with closing(console):
                    tuple(console.request('select', (7,)))
                    tuple(console.request('evaluate', (7, '3 4')))
                    replacement = path.with_name('next.sqlite')
                    Pool().save(replacement)
                    replacement.replace(path)
                    with patch('d0_sqlite._database_identity', wraps=_database_identity) as identity:
                        (_, (line, _, _), _), = console.request('evaluate', (7, '8 4'))
                        self.assertEqual(line, '0 12')
                        self.assertEqual(identity.call_count, 0)
                        rows = tuple(console.request('evaluate', (7, '2-4 4')))
                        self.assertEqual(tuple(row[1] for row in rows[:-1]), ('0 6', '0 7', '0 8'))
                        self.assertEqual(identity.call_count, 0)
                        tuple(console.request('leave', (7, True)))
                        self.assertGreater(identity.call_count, 0)
            support = Pool().load(path, programs=[7]).analyze(7).parts[0].word.prepared.support
            self.assertIn(3, support.nodes)

    def test_oversized_committed_reply_recovers_from_the_supervisor_copy(self):
        with closing(PythonWorker('console', (None, False))) as worker:
            tuple(worker.request('select', 7))
            tuple(worker.request('evaluate', 7, '3 4'))
            original = stop(worker)
            with self.assertRaises(WorkerStopped):
                tuple(worker.request('evaluate', 7, '3 4'))
            before = worker.cache.connection.execute(
                'SELECT count(*) FROM d0_entries').fetchone()
            # Start an ordinary worker with a small private framing limit. This
            # exercises real child termination without allocating a huge reply.
            from pid_worker import _receive, _send_start
            module = Path(sys.modules['pid_worker'].__file__).resolve()
            script = ("import sys; sys.path.insert(0,sys.argv[1]); import pid_worker; "
                      "pid_worker._main.__globals__['_FRAME_BYTES']=2048; pid_worker._main('console')")
            process = subprocess.Popen((sys.executable, '-B', '-c', script, module.parent),
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            worker.process = process
            # The SQLite image travels outside the bounded command frame.
            _send_start(process.stdin, worker.options, worker.cache, ())
            self.assertEqual(_receive(process.stdout), 'ready')
            with self.assertRaisesRegex(WorkerStopped, 'límite de transporte'):
                tuple(worker.request('evaluate', 7, '2' + '0'*1950 + ' 0'))
            self.assertIsNone(worker.process)
            self.assertEqual(worker.cache.connection.execute(
                'SELECT count(*) FROM d0_entries').fetchone(), before)
            (line, growth, _), = worker.request('evaluate', 7, '3 4')
            self.assertEqual((line, growth), ('0 7', 0))
            self.assertIsNot(worker.process, original)

    def test_worker_starts_from_an_absolute_console_path_without_pythonpath(self):
        script = (Path(__file__).resolve().parents[1] / 'console.py').resolve()
        environment = dict(os.environ)
        environment.pop('PYTHONPATH', None)
        args = (sys.executable, '-B', script)
        source = '7\n3 4\n0\n0\n'
        output = '2> 0 7'
        if find_spec('gmpy2') is None:
            # Exercise the worker explicitly where the console does not
            # select its GMP-assisted worker by default.
            bootstrap = ("import sys; from pathlib import Path; "
                         "sys.path.insert(0,str(Path(sys.argv[1]).parent)); "
                         "from pid_worker import PythonWorker; w=PythonWorker('console',(None,False)); "
                         "tuple(w.request('select',7)); print(tuple(w.request('evaluate',7,'3 4'))[0][0]); "
                         "w.close()")
            args = (sys.executable, '-B', '-c', bootstrap, script)
            source, output = None, '0 7'
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD, prefix='worker-cwd-') as folder:
            with open(Path(folder)/'console.py', 'w', encoding='utf-8') as unrelated:
                unrelated.write("raise RuntimeError('wrong checkout')\n")
            run = subprocess.run(args, input=source, cwd=folder, env=environment,
                                 capture_output=True, encoding='utf-8', timeout=15)
            self.assertEqual((run.returncode, run.stderr), (0, ''))
            self.assertIn(output, run.stdout.splitlines())

    def test_memory_delta_accepts_sqlite_parameter_types(self):
        with closing(CacheWrites(None)) as worker, closing(MemoryCache()) as parent:
            worker.execute('BEGIN')
            worker.execute('CREATE TABLE fixture(value)')
            values = [(None,), ('\u03c0\U0001f40d',), (b'\x01',), (7,), (3.5,)]
            worker.executemany('INSERT INTO fixture VALUES(?)', values)
            worker.commit()
            parent.apply(worker.take())
            self.assertEqual(parent.connection.execute('SELECT value FROM fixture').fetchall(), values)

    def test_exhausted_memory_copy_keeps_the_last_confirmed_state(self):
        with closing(PythonWorker('console', (None, False))) as worker:
            tuple(worker.request('select', 7))
            tuple(worker.request('evaluate', 7, '3 4'))
            before = worker.cache.connection.execute(
                'SELECT count(*) FROM d0_entries').fetchone()
            error = sqlite3.OperationalError('recovery cache full')
            with patch.object(worker.cache, 'apply', side_effect=error):
                with self.assertRaisesRegex(WorkerStopped, 'copia de recuperación'):
                    tuple(worker.request('evaluate', 7, '2 0'))
            self.assertIsNone(worker.process)
            self.assertEqual(worker.cache.connection.execute(
                'SELECT count(*) FROM d0_entries').fetchone(), before)
            (line, growth, _), = worker.request('evaluate', 7, '3 4')
            self.assertEqual((line, growth), ('0 7', 0))

    def test_full_child_journal_discards_unconfirmed_state_in_both_services(self):
        from pid import encode

        for service, options in (('console', (None, False)), ('compiler', (100_000, 1 << 20))):
            with self.subTest(service=service), closing(PythonWorker(service, options)) as worker:
                if service == 'console':
                    worker.call('select', 7)
                    warm_request = ('evaluate', 7, '3 4')
                else:
                    warm_request = ('apply', 7, (3, 4))
                worker.call(*warm_request)
                connection = worker.cache.connection
                confirmed = tuple(connection.iterdump())

                # Constrain the child to the existing SQLite pages, so the
                # confirmed image fits but a substantial new plan does not.
                with at_cache_capacity(worker) as page_size:
                    length = max(240, min(1000, page_size//32))
                    pid, names = encode(tuple(((i,), (), (i+1,)) for i in range(length)))
                    pressure = ('select', pid) if service == 'console' else ('apply', pid, (1,)*len(names))
                    worker._start()
                    rejected = worker.process
                    with self.assertRaisesRegex(WorkerStopped, 'copia de recuperación'):
                        worker.call(*pressure)
                    self.assertIsNone(worker.process)
                    self.assertIsNotNone(rejected.poll())
                    self.assertEqual(tuple(connection.iterdump()), confirmed)

                    # The replacement is still at the same capacity. A
                    # request whose recovery facts are already known works.
                    result = worker.call(*warm_request)
                    self.assertEqual(result[:2], ('0 7', 0) if service == 'console' else (0, 7))
                    self.assertIsNot(worker.process, rejected)
                    self.assertEqual(tuple(connection.iterdump()), confirmed)

    def test_full_child_fallback_preserves_confirmed_debt_for_disk(self):
        from pid import encode

        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD, prefix='worker-full-') as folder:
            path = Path(folder)/'knowledge.sqlite'
            Pool().save(path)
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TRIGGER deny_object BEFORE INSERT ON d0_objects "
                           "BEGIN SELECT RAISE(ABORT,'unavailable disk cache'); END")
            with closing(PythonWorker('console', (str(path), False))) as worker:
                worker.call('select', 7)
                self.assertEqual(worker.call('evaluate', 7, '3 4')[0], '0 7')
                self.assertEqual(worker.pending_disk, {7})
                running = worker.process

                # Disk-only failure retains its own classification.
                with self.assertRaisesRegex(RuntimeError, 'SQLite: unavailable disk cache') as error:
                    worker.call('leave', 7, True)
                self.assertNotIsInstance(error.exception, WorkerStopped)
                self.assertIs(worker.process, running)
                self.assertIsNone(running.poll())
                confirmed = tuple(worker.cache.connection.iterdump())

                with at_cache_capacity(worker) as page_size:
                    length = max(240, min(1000, page_size//32))
                    pid, _ = encode(tuple(((i,), (), (i+1,)) for i in range(length)))
                    with self.assertRaisesRegex(WorkerStopped, 'copia de recuperación'):
                        worker.call('select', pid)
                    self.assertIsNone(worker.process)
                    self.assertEqual(worker.pending_disk, {7})
                    self.assertEqual(tuple(worker.cache.connection.iterdump()), confirmed)

                    with closing(sqlite3.connect(path)) as db:
                        db.execute('DROP TRIGGER deny_object')
                    self.assertGreater(worker.call('leave', 7, True)[0], 0)
                    self.assertFalse(worker.pending_disk)
            analysis = Pool().load(path, programs=[7]).analyze(7)
            self.assertIn(3, analysis.parts[0].word.prepared.support.nodes)

    def test_interrupted_console_block_preserves_only_the_published_prefix(self):
        from console import _BatchOutput, _ManagedSession

        rows = (('3 4', '3 4'), ('3 0', '3 0'), ('9 0', '9 0'))
        for during in ('confirmation', 'publication'):
            with self.subTest(during=during), closing(_ManagedSession(None, batch=True)) as session:
                self.assertEqual(session.select(7).width, 2)
                process = session.worker.process
                target = session.worker if during == 'confirmation' else session
                method = '_reply' if during == 'confirmation' else '_write_evaluation'
                original = getattr(target, method)

                def interrupt_after(*args):
                    result = original(*args)
                    signal.raise_signal(signal.SIGINT)
                    return result

                with redirect_stdout(StringIO()) as stdout, session.interrupts():
                    output = _BatchOutput()
                    with patch.object(target, method, side_effect=interrupt_after):
                        session.evaluate_many(rows, '2> ', output)
                    transcript = stdout.getvalue().splitlines()
                    self.assertEqual([line for line in transcript if line.startswith('2> ')], ['2> 3 4'])
                    self.assertIn('0 7', transcript)
                    self.assertIsNone(session.worker.process)
                    self.assertIsNotNone(process.poll())

                    with closing(CacheWrites(session.worker.cache.snapshot())) as confirmed:
                        analysis = load(None, _memory=confirmed, programs=[7]).analyze(7)
                        support = analysis.parts[0].word.prepared.support
                        self.assertIn(3, support.nodes)
                        self.assertNotIn(1, support.nodes)
                    self.assertTrue(session.cancelled)
                result = session.worker.call('evaluate', 7, '8 9')
                self.assertEqual(result[:2], ('0 17', 0))

    def test_unconfirmed_worker_exit_keeps_prior_in_memory_facts(self):
        with closing(PythonWorker('console', (None, False))) as worker:
            (width, size, _), = worker.request('select', 7)
            self.assertEqual(width, 2)
            self.assertGreater(size, 0)
            rows = tuple(worker.request('evaluate', 7, '3-4 4'))
            self.assertEqual(rows[:2], ('0 7', '0 8'))
            prior = worker.cache.connection.execute(
                'SELECT count(*) FROM d0_entries').fetchone()
            self.assertGreater(prior[0], 0)
            original = stop(worker)
            with self.assertRaises(WorkerStopped):
                tuple(worker.request('evaluate', 7, '1 0'))
            self.assertEqual(worker.cache.connection.execute(
                'SELECT count(*) FROM d0_entries').fetchone(), prior)
            rows = tuple(worker.request('evaluate', 7, '3 4'))
            line, growth, _ = rows[0]
            self.assertEqual(line, '0 7')
            self.assertIsNot(worker.process, original)
            self.assertEqual(growth, 0)
            self.assertEqual(tuple(worker.request('leave', 7, True)), ((0, 0),))

    def test_worker_recovery_preserves_pending_file_facts(self):
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD, prefix='worker-cache-') as folder:
            path = Path(folder)/'knowledge.sqlite'
            Pool().save(path)
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TRIGGER deny_worker_fact BEFORE INSERT ON d0_entries "
                           "BEGIN SELECT RAISE(ABORT,'pending worker fact'); END")
            with closing(PythonWorker('console', (str(path), False))) as worker:
                tuple(worker.request('select', 7))
                self.assertEqual(tuple(worker.request('evaluate', 7, '3 4'))[0][0], '0 7')
                self.assertEqual(worker.pending_disk, {7})
                stop(worker)
                with self.assertRaises(WorkerStopped):
                    tuple(worker.request('leave', 7, True))
                with closing(sqlite3.connect(path)) as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM d0_entries').fetchone(), (0,))
                    db.execute('DROP TRIGGER deny_worker_fact')
                (saved, _), = worker.request('leave', 7, True)
                self.assertGreater(saved, 0)
                self.assertFalse(worker.pending_disk)
                self.assertIsNone(worker.cache._connection)
            prepared = Pool().load(path, programs=[7]).analyze(7).parts[0].word.prepared
            self.assertIn(3, prepared.support.nodes)

    def test_durable_debts_clear_only_after_reply_and_accept_fresh_batch_fallback(self):
        from console import _ConsoleWorker
        from pid_worker import _receive, _run_block
        from test_repl import ROTATE

        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD, prefix='worker-debts-') as folder:
            path = Path(folder)/'knowledge.sqlite'
            with closing(CacheWrites()) as memory:
                with closing(_ConsoleWorker((str(path), False), memory, set())) as handler:
                    with closing(PythonWorker('console', (str(path), False))) as supervisor:
                        original = handler.save

                        def dispatch(action, *args):
                            final, value, debt = next(handler.request(action, args))
                            self.assertTrue(final)
                            supervisor._accept_cache(memory.take(), debt)
                            if isinstance(debt, tuple):
                                handler.confirm_recovery_debt()
                            return value, debt

                        # Put two separately owned pools in debt. Saving B
                        # must not discard the still-unconfirmed records of A.
                        seed = Pool()
                        seed.analyze(7)
                        seed.analyze(ROTATE)
                        seed.save(path)
                        dispatch('select', 7)
                        dispatch('select', ROTATE)
                        with patch.object(handler, 'save', side_effect=RuntimeError('forced disk fallback')):
                            dispatch('evaluate', 7, '3 4')
                            dispatch('evaluate', ROTATE, '1 2 3')
                        cache = supervisor.cache
                        self.assertEqual(supervisor.pending_disk, {7, ROTATE})
                        self.assertTrue(cache.present)
                        self.assertEqual(dispatch('leave', ROTATE, False)[1], (ROTATE,))
                        self.assertEqual(supervisor.pending_disk, {7})
                        self.assertIs(supervisor.cache, cache)
                        self.assertTrue(memory.present)

                        # Cut the durable reply for A after COMMIT but before
                        # accepting it. The supervisor still owns its debts.
                        final, _, paid = next(handler.request('leave', (7, False)))
                        self.assertTrue(final)
                        self.assertEqual(paid, (7,))
                        self.assertEqual(supervisor.pending_disk, {7})
                        self.assertIs(supervisor.cache, cache)
                        self.assertTrue(memory.present)
                        supervisor._accept_cache([], paid)
                        handler.confirm_recovery_debt()
                        self.assertFalse(supervisor.pending_disk)
                        self.assertIsNone(supervisor.cache._connection)
                        self.assertIsNone(memory._connection)

                        # Make another debt; within one dispatched block, pay
                        # it and then fail the next disk checkpoint. The fresh
                        # backup must include all IDs it independently needs.
                        with patch.object(handler, 'save', side_effect=RuntimeError('forced disk fallback')):
                            dispatch('evaluate', 7, '1 0')
                        remaining_saves = iter((True, False))

                        def continue_or_fail(**kwargs):
                            if next(remaining_saves):
                                return original(**kwargs)
                            raise RuntimeError('new debt')

                        replies = BytesIO()
                        with (patch.object(handler, 'save', side_effect=continue_or_fail),
                              patch('d0_sqlite.checkpoint_pending', return_value=True)):
                            _run_block('console', handler, memory, replies, 'evaluate',
                                       ((7, '1 0'), (7, '0 6')))
                        replies.seek(0)
                        for expected in ((7,), 7):
                            _, _, statements, debt, error = _receive(replies)
                            self.assertIsNone(error)
                            self.assertEqual(debt, expected)
                            supervisor._accept_cache(statements, debt)
                        with closing(CacheWrites(supervisor.cache.snapshot())) as recovered:
                            plan = load(None, _memory=recovered, programs=[7]).analyze(7)
                            self.assertEqual(plan.apply((0, 6)), (0, 6))

    def test_python_compiler_restarts_on_later_application(self):
        with PythonEvaluator(isolated=True).session() as evaluator:
            self.assertEqual(evaluator.apply(7, (3, 4)), (0, 7))
            self.assertTrue(evaluator._worker.cache.present)
            first = stop(evaluator._worker)
            with self.assertRaises(WorkerExited):
                evaluator.apply(7, (99, 1))
            self.assertEqual(evaluator.apply(7, (3, 9)), (0, 12))
            self.assertIsNot(evaluator._worker.process, first)

    def test_ram_console_only_probes_snapshot_after_worker_replacement(self):
        from console import _ConsoleWorker

        with closing(CacheWrites()) as memory, closing(MemoryCache()) as supervisor:
            with closing(_ConsoleWorker((None, False), memory, set())) as worker:
                with patch.object(worker, 'load_resident', wraps=worker.load_resident) as load:
                    for action, args in (('select', (7,)), ('evaluate', (7, '3 4')),
                                         ('select', (1,))):
                        tuple(worker.request(action, args))
                        supervisor.apply(memory.take())
                    load.assert_not_called()

            with closing(CacheWrites(supervisor.snapshot())) as restored:
                with closing(_ConsoleWorker((None, False), restored, set())) as worker:
                    with patch.object(worker, 'load_resident', wraps=worker.load_resident) as load:
                        analysis = worker._select(7)
                        load.assert_called_once_with(None, (7, worker.limits), _memory=restored)
                    self.assertIn(3, analysis.parts[0].word.prepared.support.nodes)
                    self.assertEqual(analysis.apply((3, 4)), (0, 7))

    def test_recent_recovery_shares_children_and_keeps_later_pids_lazy(self):
        from compiler.backends import _CompilerWorker
        from console import _ConsoleWorker
        from d0_journal import Journal
        from d0_sqlite import checkpoint
        from test_hierarchy import fixture, literal_hierarchy
        from test_sqlite_layers import FIRST, SECOND, VALUES, recipe_child

        first, second = [fixture(tree, VALUES) for tree in (FIRST, SECOND)]
        pool = Pool()
        pool._journal = Journal(True)
        for pid, _, values, _ in (first, second):
            pool.analyze(pid).apply(values)
        pool.analyze(7).apply((3, 4))
        with closing(CacheWrites()) as source:
            checkpoint(pool, None, _memory=source)
            image = source.snapshot()

        recent = (first[0], second[0])
        for service in ('console', 'compiler'):
            with self.subTest(service=service), closing(CacheWrites(image)) as cache:
                if service == 'console':
                    worker = _ConsoleWorker((None, False), cache, set(), recent)

                    def restored(pid, values):
                        return worker._select(pid).pool
                else:
                    worker = _CompilerWorker((100_000, 1 << 20), cache, recent)

                    def restored(pid, values):
                        list(worker.request('apply', (pid, values)))
                        return worker.resident[pid]
                joined = restored(first[0], first[2])
                self.assertNotIn(7, worker.resident)
                self.assertIs(restored(second[0], second[2]), joined)
                _, tree, values, names = first
                stop = names.index(7)
                result = joined.analyze(first[0]).evaluate(values, 16, stop_variable=stop)
                self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                                 literal_hierarchy(tree, values, 16, stop))
                left, right = [recipe_child(joined.analyze(pid)).analysis.recipe for pid in recent]
                self.assertIs(left, right)
                later = restored(7, (3, 4))
                self.assertIn(3, later.analyze(7).parts[0].word.prepared.support.nodes)

    def test_recent_recovery_byte_limit_retries_only_requested_root(self):
        from d0_journal import Journal
        from d0_sqlite import checkpoint, recover_recent
        from pid import Limits
        from test_hierarchy import fixture
        from test_sqlite_layers import FIRST, VALUES

        other, _, values, _ = fixture(FIRST, VALUES)
        pool = Pool()
        pool._journal = Journal(True)
        pool.analyze(other).apply(values)
        pool.analyze(7).apply((3, 4))
        with closing(CacheWrites()) as cache:
            checkpoint(pool, None, _memory=cache)
            key, = cache.connection.execute(
                'SELECT value FROM l0_programs ORDER BY length(key) DESC LIMIT 1').fetchone()
            # A large accessory row exceeds the raw closure budget. The
            # requested root should recover without validating that row.
            cache.connection.execute('INSERT INTO d0_entries VALUES(?,?,?,?)',
                                     (key, 250, b'oversized', b'x' * (256 << 10)))
            recovered = recover_recent(cache, 7, (other,), Limits())
            self.assertEqual({pid for pid, _ in recovered._analyses}, {7})
            self.assertIn(3, recovered.analyze(7).parts[0].word.prepared.support.nodes)
            self.assertFalse(cache.in_transaction)

    def test_recent_recovery_distinguishes_null_blobs_from_oversized_rows(self):
        from d0_journal import Journal
        from d0_sqlite import _program_key, checkpoint, recover_recent
        from pid import Limits, encode
        from test_l0_generic_sqlite import RECURRENT

        other = encode(RECURRENT)[0]
        pool = Pool()
        pool._journal = Journal(True)
        pool.analyze(other).parts[0].word.generic().run((7, 3, 0), 32)
        pool.analyze(7).apply((3, 4))
        with closing(CacheWrites()) as source:
            checkpoint(pool, None, _memory=source)
            image = source.snapshot()
        for table, column in (('d0_objects', 'data'), ('d0_entries', 'key'),
                              ('d0_entries', 'value'), ('l0_runtime', 'value')):
            with self.subTest(table=table, column=column), closing(CacheWrites(image)) as cache:
                db = cache.connection
                owner, = db.execute('SELECT value FROM l0_programs WHERE key=?',
                                    (_program_key(other, Limits()),)).fetchone()
                if table == 'd0_objects':
                    statement, args = 'UPDATE d0_objects SET data=NULL WHERE id=?', (owner,)
                elif table == 'd0_entries':
                    statement = 'INSERT INTO d0_entries VALUES(?,250,?,?)'
                    args = (owner, None, b'x') if column == 'key' else (owner, b'x', None)
                else:
                    statement, args = "UPDATE l0_runtime SET value=NULL WHERE key='ledger'", ()
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(statement, args)
                # A snapshot with a weakened schema can contain a genuine NULL.
                db.execute(f'CREATE TABLE replacement AS SELECT * FROM {table}')
                db.execute(f'DROP TABLE {table}')
                db.execute(f'ALTER TABLE replacement RENAME TO {table}')
                self.assertEqual(db.execute(statement, args).rowcount, 1)
                with self.assertRaisesRegex(ValueError, 'expected a D0 cache BLOB'):
                    recover_recent(cache, 7, (other,), Limits())
                self.assertFalse(cache.in_transaction)
                recovered = recover_recent(cache, 7, (), Limits())
                self.assertEqual(recovered.analyze(7).apply((3, 4)), (0, 7))
                db.execute(f'UPDATE {table} SET {column}=zeroblob(?) WHERE {column} IS NULL', (256 << 10,))
                bounded = recover_recent(cache, 7, (other,), Limits())
                self.assertEqual({pid for pid, _ in bounded._analyses}, {7})

    def test_recent_proof_restore_does_not_checkpoint_clean_query(self):
        from compiler.backends import _CompilerWorker
        from console import _ConsoleWorker
        from d0_journal import Journal
        from d0_sqlite import checkpoint, checkpoint_pending
        from l0_words import Ledger
        from pid import encode
        from test_l0_generic_sqlite import RECURRENT

        pid = encode(RECURRENT)[0]
        pool = Pool()
        pool._journal = Journal(True)
        plan = pool.analyze(pid)
        generic = plan.parts[0].word.generic()
        generic.store.clocks_for(generic.store.lookup((7, 3, 0)))
        self.assertGreater(pool._l0_ledger.proof_count, 0)
        expected = plan.apply((7, 3, 0))
        pool.analyze(7).apply((3, 4))
        with closing(CacheWrites()) as source:
            checkpoint(pool, None, _memory=source)
            image = source.snapshot()

        for service in ('compiler', 'console'):
            with self.subTest(service=service), closing(CacheWrites(image)) as cache:
                if service == 'compiler':
                    worker = _CompilerWorker((100_000, 1 << 20), cache, (pid, 7))
                    recovered = worker._recover(pid)
                else:
                    worker = _ConsoleWorker((None, False), cache, set(), (pid, 7))
                    recovered = worker._select(pid).pool
                    worker.selected_bytes()
                self.assertTrue(recovered._journal.runtime_saved)
                self.assertFalse(checkpoint_pending(recovered))
                self.assertEqual(recovered._l0_ledger.proof_count, 0)
                with patch.object(Ledger, 'snapshot', side_effect=AssertionError('export of restored proofs')):
                    if service == 'compiler':
                        self.assertEqual(list(worker.request('apply', (pid, (7, 3, 0)))),
                                         [(True, expected, None)])
                    else:
                        (_, (line, growth, _), _), = worker.request('evaluate', (pid, '7 3 0'))
                        self.assertEqual((line, growth), (' '.join(map(str, expected)), 0))
                self.assertEqual(cache.take(), [])

    def test_python_memory_checkpoint_roundtrips_with_sqlite_canonical_reader(self):
        from d0_journal import Journal
        from d0_sqlite import checkpoint

        pool = Pool()
        pool._journal = Journal(True)
        expected = pool.analyze(7).evaluate((3, 4), 8, stop_variable=0)
        with closing(CacheWrites(None)) as source, closing(MemoryCache()) as parent:
            counters = checkpoint(pool, None, _memory=source)
            self.assertGreater(counters['written_bytes'], 0)
            parent.apply(source.take())
            self.assertEqual(checkpoint(pool, None, _memory=source)['written_bytes'], 0)
            self.assertEqual(source.take(), [])
            with closing(CacheWrites(parent.snapshot())) as target:
                restored = load(None, _memory=target, programs=[7])
                prepared = restored.analyze(7).parts[0].word.prepared
                self.assertIn(3, prepared.support.nodes)
                self.assertEqual(restored.analyze(7).evaluate((3, 4), 8, stop_variable=0), expected)

    def test_ram_checkpoint_reuses_schema_after_commit_and_revalidates_new_images(self):
        from d0_journal import Journal
        from d0_sqlite import checkpoint

        def prepare(pid):
            pool = Pool()
            pool._journal = Journal(True)
            pool.analyze(pid)
            return pool

        def metadata_queries(statements):
            return [sql for sql in statements if 'SELECT name FROM sqlite_master' in sql]

        first = prepare(7)
        with closing(CacheWrites()) as source, closing(MemoryCache()) as parent:
            with patch.object(source, 'commit', side_effect=sqlite3.OperationalError('failed commit')):
                with self.assertRaisesRegex(sqlite3.OperationalError, 'failed commit'):
                    checkpoint(first, None, _memory=source)
            self.assertFalse(source.present)
            self.assertEqual(source.take(), [])
            self.assertFalse(source.connection.execute('SELECT name FROM sqlite_master').fetchall())

            checkpoint(first, None, _memory=source)
            parent.apply(source.take())
            statements = []
            source.connection.set_trace_callback(statements.append)
            checkpoint(prepare(8), None, _memory=source)
            parent.apply(source.take())
            self.assertFalse(metadata_queries(statements))
            self.assertFalse(any(sql.startswith('CREATE TABLE') for sql in statements))

            with closing(CacheWrites(parent.snapshot())) as restored:
                statements = []
                restored.connection.set_trace_callback(statements.append)
                checkpoint(prepare(9), None, _memory=restored)
                self.assertEqual(len(metadata_queries(statements)), 1)
                parent.apply(restored.take())
                self.assertEqual(load(None, _memory=restored, programs=[9]).analyze(9).width, 3)

            source.close()
            checkpoint(prepare(7), None, _memory=source)
            self.assertEqual(load(None, _memory=source, programs=[7]).analyze(7).width, 2)


class NativeAdapterRecovery(unittest.TestCase):
    def test_worker_oom_does_not_drop_the_gmp_supervisor_or_analysis(self):
        executable = require_native()
        with patch.dict(os.environ, PID_TEST_WORKER_REQUEST='applyl0 0 1 2 99 1',
                        PID_TEST_WORKER_BOUNDARY='before_request'):
            with GmpEvaluator(executable).session() as evaluator:
                self.assertEqual(evaluator.apply(7, (3, 4)), (0, 7))
                process, first = evaluator._process, evaluator._analyses[7]
                with self.assertRaises(WorkerMemoryError):
                    evaluator.apply(7, (99, 1))
                self.assertIs(evaluator._process, process)
                self.assertEqual(evaluator._analyses[7], first)
                self.assertEqual(evaluator.apply(7, (8, 7)), (0, 15))

    def test_full_recovery_journal_retires_the_gmp_supervisor(self):
        executable = require_native()
        with patch.dict(os.environ, PID_TEST_WORKER_REQUEST='analyze 11',
                        PID_TEST_WORKER_BOUNDARY='journal_full'):
            with GmpEvaluator(executable).session() as evaluator:
                self.assertEqual(evaluator.apply(7, (3, 4)), (0, 7))
                process = evaluator._process
                with self.assertRaisesRegex(WorkerExited, 'GMP recovery journal is full'):
                    evaluator.apply(11, (1, 2, 3))
                self.assertIsNone(evaluator._process)
                self.assertIsNotNone(process.poll())
                self.assertEqual(evaluator.apply(7, (8, 7)), (0, 15))
                self.assertIsNot(evaluator._process, process)

    def test_old_native_transport_failure_rebinds_only_after_failed_request(self):
        with GmpEvaluator(require_native()).session() as evaluator:
            self.assertEqual(evaluator.apply(7, (3, 4)), (0, 7))
            first = evaluator._process
            first.kill()
            first.wait()
            with self.assertRaises(WorkerExited):
                evaluator.apply(7, (7, 9))
            self.assertEqual(evaluator.apply(7, (9, 4)), (0, 13))
            self.assertIsNot(evaluator._process, first)

    def test_operand_budget_matches_python_and_gmp(self):
        with (PythonEvaluator(isolated=False, max_bits=4).session() as python,
              GmpEvaluator(require_native(), max_bits=4).session() as native):
            for engine in (python, native):
                with self.assertRaisesRegex(EvaluationError, 'entrada supera'):
                    engine.apply(583073367, (8, 16, 20))
                self.assertEqual(engine.apply(7, (1, 1)), (0, 2))
