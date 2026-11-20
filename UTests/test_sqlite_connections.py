"""SQLite read and write windows, bounded contention and durable checkpoints."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
import os
import sqlite3
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from d0 import Pool
from d0_journal import Journal
from d0_sqlite import (SqliteWindow, _CacheConnection, _SqliteRetryPending, checkpoint,
                       load, load_resident)
from pid import Limits


class _FailedRollback(sqlite3.Connection):
    def rollback(self):
        raise sqlite3.OperationalError('simulated rollback failure')


class CacheConnectionTests(unittest.TestCase):
    def setUp(self):
        build = Path(__file__).resolve().parents[1]/'build'
        build.mkdir(exist_ok=True)
        directory = TemporaryDirectory(dir=build, prefix='cache-connection-')
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)/'cache.sqlite'

    def open_with_failed_rollback(self, window, *, write):
        connect = sqlite3.connect
        with patch('d0_sqlite.sqlite3.connect',
                   side_effect=lambda *args, **opts: connect(*args, factory=_FailedRollback, **opts)):
            return window.acquire(self.path, write=write)

    def test_write_rollback_failure_preserves_primary_error_and_pending_facts(self):
        seed = Pool()
        seed.analyze(11)
        seed.save(self.path)
        pool = Pool()
        pool._journal = Journal(True)
        pool.analyze(7)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TRIGGER reject_program BEFORE INSERT ON l0_programs "
                       "BEGIN SELECT RAISE(ABORT,'primary write failure'); END")
        with SqliteWindow(self.path) as window:
            reader = window.acquire(self.path, write=False)
            writer = self.open_with_failed_rollback(window, write=True)
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'primary write failure') as caught:
                checkpoint(pool, self.path, connection=window)
            if hasattr(caught.exception, 'add_note'):
                self.assertIn('simulated rollback failure', ' '.join(caught.exception.__notes__))
            self.assertTrue(pool._journal)
            self.assertIs(window.acquire(self.path, write=False), reader)
            self.assertIsNone(load_resident(self.path, (7, Limits()), connection=window))
            with closing(sqlite3.connect(self.path)) as db:
                db.execute('DROP TRIGGER reject_program')
            self.assertIsNot(window.acquire(self.path, write=True), writer)
            self.assertGreater(checkpoint(pool, self.path, connection=window)['written_bytes'], 0)
            self.assertFalse(pool._journal)
            self.assertIsNotNone(load_resident(self.path, (7, Limits()), connection=window))

    def test_read_rollback_failure_preserves_primary_error_and_reopens_reader(self):
        pool = Pool()
        pool.analyze(7)
        pool.save(self.path)
        with SqliteWindow(self.path) as window:
            writer = window.acquire(self.path, write=True)
            reader = self.open_with_failed_rollback(window, write=False)
            primary = sqlite3.OperationalError('primary read failure')
            with patch('d0_sqlite_selection.select', side_effect=primary):
                with self.assertRaisesRegex(ValueError, 'invalid D0 SQLite cache') as caught:
                    load_resident(self.path, (7, Limits()), connection=window)
            self.assertIs(caught.exception.__cause__, primary)
            if hasattr(caught.exception, 'add_note'):
                self.assertIn('simulated rollback failure', ' '.join(caught.exception.__notes__))
            self.assertIsNot(window.acquire(self.path, write=False), reader)
            self.assertIs(window.acquire(self.path, write=True), writer)
            self.assertIsNotNone(load_resident(self.path, (7, Limits()), connection=window))

    def test_read_without_a_match_reports_rollback_failure(self):
        pool = Pool()
        pool.analyze(7)
        pool.save(self.path)
        with SqliteWindow(self.path) as window:
            self.open_with_failed_rollback(window, write=False)
            with self.assertRaisesRegex(sqlite3.OperationalError, 'simulated rollback failure'):
                load_resident(self.path, (11, Limits()), connection=window)
            self.assertIsNone(load_resident(self.path, (11, Limits()), connection=window))

    def test_separate_transactions_are_visible_to_other_connections(self):
        pool = Pool()
        pool._journal = Journal(True)
        request = 7, Limits()
        connect = sqlite3.connect
        with _CacheConnection(self.path) as connection:
            with patch('d0_sqlite.sqlite3.connect', wraps=connect) as opened:
                self.assertIsNone(load_resident(self.path, request, connection=connection))
                self.assertFalse(self.path.exists())
                pool.analyze(7)
                self.assertGreater(checkpoint(pool, self.path, connection=connection)['written_bytes'], 0)
                self.assertIsNotNone(load_resident(self.path, request, connection=connection))
                self.assertIsNone(load_resident(self.path, (11, Limits()), connection=connection))
                self.assertEqual(opened.call_count, 2)
                self.assertEqual(opened.call_args.args[0], self.path.as_uri()+'?mode=ro')
            reader = connection.acquire(self.path, write=False)
            handle = connection.acquire(self.path, write=True)
            self.assertIsNot(reader, handle)
            self.assertFalse(handle.in_transaction)
            with closing(connect(self.path, isolation_level=None, timeout=0)) as outside:
                outside.execute('BEGIN IMMEDIATE')
                self.assertEqual(checkpoint(pool, self.path, connection=connection)['written_bytes'], 0)
                self.assertFalse(handle.in_transaction)
            other = Pool()
            other.analyze(11)
            other.save(self.path)
            self.assertIsNotNone(load_resident(self.path, (11, Limits()), connection=connection))
        with self.assertRaises(sqlite3.ProgrammingError):
            handle.execute('SELECT 1')
        with self.assertRaises(sqlite3.ProgrammingError):
            reader.execute('SELECT 1')

    def test_failed_checkpoint_rolls_back_without_losing_the_journal(self):
        seed = Pool()
        seed.analyze(11)
        seed.save(self.path)
        pool = Pool()
        pool._journal = Journal(True)
        pool.analyze(7)
        with closing(sqlite3.connect(self.path)) as outside:
            outside.execute("CREATE TRIGGER fail_program BEFORE INSERT ON l0_programs "
                            "BEGIN SELECT RAISE(ABORT, 'refused'); END")
        with _CacheConnection(self.path) as connection:
            handle = connection.acquire(self.path, write=True)
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'refused'):
                checkpoint(pool, self.path, connection=connection)
            self.assertFalse(handle.in_transaction)
            self.assertIsNone(connection._backoff[True])
            self.assertTrue(pool._journal)
            self.assertIsNone(load_resident(self.path, (7, Limits()), connection=connection))
            with closing(sqlite3.connect(self.path)) as outside:
                outside.execute('DROP TRIGGER fail_program')
            self.assertGreater(checkpoint(pool, self.path, connection=connection)['written_bytes'], 0)
            self.assertIs(connection.acquire(self.path, write=True), handle)
            self.assertIsNotNone(load_resident(self.path, (7, Limits()), connection=connection))

    def test_replace_between_windows_reopens_and_rebinds(self):
        pool = Pool()
        pool._journal = Journal(True)
        pool.analyze(7)
        with _CacheConnection(self.path) as connection:
            checkpoint(pool, self.path, connection=connection)
            handle = connection.acquire(self.path, write=False)
            connection.close()
            replacement = self.path.with_name('replacement.sqlite')
            outside = Pool()
            outside.analyze(11)
            outside.save(replacement)
            replacement.replace(self.path)
            self.assertTrue(checkpoint(pool, self.path, connection=connection)['fallback'])
            self.assertIsNot(connection.acquire(self.path, write=True), handle)
            self.assertEqual({pid for pid, _ in load(self.path, connection=connection)._analyses}, {7, 11})

    def test_read_rollback_and_preexisting_transactions_are_isolated(self):
        seed = Pool()
        seed.analyze(7)
        seed.save(self.path)
        with _CacheConnection(self.path) as connection:
            handle = connection.acquire(self.path, write=True)
            handle.execute('BEGIN')
            with self.assertRaisesRegex(RuntimeError, 'already has a transaction'):
                load(self.path, connection=connection)
            self.assertTrue(handle.in_transaction)
            handle.rollback()
            reader = connection.acquire(self.path, write=False)
            with patch('d0_sqlite_selection.select', side_effect=ValueError('invalid')):
                with self.assertRaisesRegex(ValueError, 'invalid'):
                    load_resident(self.path, (7, Limits()), connection=connection)
            self.assertFalse(reader.in_transaction)
            self.assertIsNotNone(load_resident(self.path, (7, Limits()), connection=connection))
            with self.assertRaisesRegex(ValueError, 'different cache file'):
                connection.acquire(self.path.with_name('another.sqlite'), write=True)

    def test_readonly_handle_remains_independent_of_writes_and_wal_mode(self):
        pool = Pool()
        pool._journal = Journal(True)
        pool.analyze(7)
        checkpoint(pool, self.path)
        with SqliteWindow(self.path, wal_full=True) as connection:
            with patch('d0_sqlite._wal_reset_fixed', return_value=True), patch(
                'd0_sqlite.sqlite3.connect', wraps=sqlite3.connect
            ) as opened:
                self.assertIsNotNone(load_resident(self.path, (7, Limits()), connection=connection))
                opened.assert_called_once_with(self.path.as_uri()+'?mode=ro', uri=True,
                                               isolation_level=None, timeout=0)
            readonly = connection.acquire(self.path, write=False)
            self.assertEqual(readonly.execute('PRAGMA journal_mode').fetchone(), ('delete',))
            with self.assertRaises(sqlite3.OperationalError):
                readonly.execute('CREATE TABLE should_not_exist(x)')
            pool.analyze(11)
            checkpoint(pool, self.path, connection=connection)
            self.assertIs(connection.acquire(self.path, write=False), readonly)
            self.assertIsNotNone(load_resident(self.path, (11, Limits()), connection=connection))

    def test_write_lock_backs_off_without_discarding_pending_facts(self):
        pool = Pool()
        pool._journal = Journal(True)
        pool.analyze(7)
        checkpoint(pool, self.path)
        pool.analyze(11)
        trace = []
        with SqliteWindow(self.path) as window, closing(sqlite3.connect(self.path, timeout=0)) as peer:
            writer = window.acquire(self.path, write=True)
            writer.set_trace_callback(trace.append)
            peer.execute('BEGIN IMMEDIATE')
            with patch('d0_sqlite.monotonic', return_value=0.0) as clock:
                for count, delay in enumerate((0.025, 0.05, 0.1, 0.2, 0.25, 0.25), 1):
                    with self.assertRaisesRegex(sqlite3.OperationalError, 'database is locked'):
                        checkpoint(pool, self.path, connection=window)
                    self.assertTrue(pool._journal)
                    self.assertFalse(writer.in_transaction)
                    self.assertEqual(trace.count('BEGIN IMMEDIATE'), count)
                    with self.assertRaises(_SqliteRetryPending):
                        checkpoint(pool, self.path, connection=window)
                    self.assertEqual(trace.count('BEGIN IMMEDIATE'), count)
                    self.assertIsNotNone(load_resident(self.path, (7, Limits()), connection=window))
                    self.assertIsNone(load_resident(self.path, (11, Limits()), connection=window))
                    clock.return_value += delay
                clock.return_value -= 0.001
                window.retry_write()
                with self.assertRaisesRegex(sqlite3.OperationalError, 'database is locked'):
                    checkpoint(pool, self.path, connection=window)
                self.assertEqual(trace.count('BEGIN IMMEDIATE'), 7)
                self.assertTrue(pool._journal)
                peer.rollback()
                with self.assertRaises(_SqliteRetryPending):
                    checkpoint(pool, self.path, connection=window)
                self.assertEqual(trace.count('BEGIN IMMEDIATE'), 7)
                window.retry_write()
                self.assertGreater(checkpoint(pool, self.path, connection=window)['written_bytes'], 0)
            self.assertFalse(pool._journal)
            self.assertIsNone(window._backoff[True])
            self.assertIsNotNone(load_resident(self.path, (11, Limits()), connection=window))

    def test_read_lock_is_transient_and_a_replaced_file_retries_immediately(self):
        seed = Pool()
        seed.analyze(7)
        seed.save(self.path)
        with SqliteWindow(self.path) as window, patch('d0_sqlite.monotonic', return_value=0.0):
            reader = window.acquire(self.path, write=False)
            with closing(sqlite3.connect(self.path, timeout=0)) as peer:
                peer.execute('BEGIN EXCLUSIVE')
                with self.assertRaisesRegex(sqlite3.OperationalError, 'database is locked'):
                    load_resident(self.path, (7, Limits()), connection=window)
                self.assertFalse(reader.in_transaction)
                with self.assertRaises(_SqliteRetryPending):
                    load_resident(self.path, (7, Limits()), connection=window)
                peer.rollback()
            window.close()
            replacement = self.path.with_name('replacement.sqlite')
            other = Pool()
            other.analyze(11)
            other.save(replacement)
            replacement.replace(self.path)
            self.assertIsNotNone(load_resident(self.path, (11, Limits()), connection=window))

    def test_transient_open_lock_uses_the_same_retry_interval(self):
        seed = Pool()
        seed.analyze(7)
        seed.save(self.path)
        request = 7, Limits()
        with SqliteWindow(self.path) as window, patch('d0_sqlite.monotonic', return_value=0.0) as clock:
            locked = sqlite3.OperationalError('database schema is locked: main')
            with patch('d0_sqlite.sqlite3.connect', side_effect=locked) as opened:
                with self.assertRaisesRegex(sqlite3.OperationalError, 'schema is locked'):
                    load_resident(self.path, request, connection=window)
                with self.assertRaises(_SqliteRetryPending):
                    load_resident(self.path, request, connection=window)
                opened.assert_called_once()
            clock.return_value = 0.025
            self.assertIsNotNone(load_resident(self.path, request, connection=window))
            self.assertIsNone(window._backoff[False])

    def test_worker_leave_retries_unblocked_disk_before_backoff_expires(self):
        from console import _ConsoleWorker
        from pid_worker import CacheWrites

        seed = Pool()
        seed.analyze(7)
        seed.save(self.path)
        memory = CacheWrites()
        self.addCleanup(memory.close)
        worker = _ConsoleWorker((str(self.path), True), memory, set())
        self.addCleanup(worker.close)
        with (patch('d0_sqlite.monotonic', return_value=0.0),
              closing(sqlite3.connect(self.path, timeout=0)) as peer):
            peer.execute('BEGIN IMMEDIATE')
            selected, = worker.request('select', (11,))
            self.assertEqual(selected[-1], 11)
            self.assertEqual(worker.pending_disk, {11})
            with self.assertRaisesRegex(RuntimeError, 'database is locked') as failure:
                tuple(worker.request('leave', (11, True)))
            self.assertIs(type(failure.exception.__cause__), sqlite3.OperationalError)
            self.assertEqual(worker.pending_disk, {11})
            self.assertIsNone(load_resident(self.path, (11, Limits())))
            peer.rollback()
            result, = worker.request('leave', (11, True))
            self.assertEqual(result[-1], (11,))
            self.assertEqual(worker.pending_disk, set())
        self.assertEqual({pid for pid, _ in Pool().load(self.path)._analyses}, {7, 11})

    def test_readonly_write_pauses_for_one_sweep_and_keeps_recovery(self):
        from console import _ConsoleWorker
        from pid_worker import CacheWrites

        seed = Pool()
        seed.analyze(7)
        seed.save(self.path)
        with closing(sqlite3.connect(self.path.as_uri()+'?mode=ro', uri=True)) as readonly:
            with self.assertRaises(sqlite3.OperationalError) as denied:
                readonly.execute('PRAGMA user_version=1')
        for batch in (False, True):
            with self.subTest(batch=batch):
                pid = 11 if batch else 19
                memory = CacheWrites()
                worker = _ConsoleWorker((str(self.path), batch), memory, set())
                try:
                    worker._select(pid)
                    with patch.object(worker, 'save', side_effect=denied.exception) as attempted:
                        responses = tuple(worker.request('evaluate', (pid, '1-40')))
                        self.assertEqual(attempted.call_count, 1)
                    self.assertEqual(len(responses), 41)
                    self.assertTrue(all(not row[0] and row[-1] == pid for row in responses[:-1]))
                    self.assertTrue(responses[-1][0])
                    self.assertEqual(worker.pending_disk, {pid})
                    self.assertIsNone(load_resident(self.path, (pid, Limits())))
                    self.assertIsNotNone(load_resident(None, (pid, Limits()), _memory=memory))
                    result, = worker.request('leave', (pid, True))
                    self.assertEqual(result[-1], (pid,))
                    self.assertEqual(worker.pending_disk, set())
                    self.assertIsNotNone(load_resident(self.path, (pid, Limits())))
                finally:
                    worker.close()
                    memory.close()

    @unittest.skipUnless(os.name == 'nt', 'requires Windows file attributes')
    def test_batch_reopens_readonly_writer_after_permission_repair(self):
        from console import _ConsoleWorker
        from pid_worker import CacheWrites

        seed = Pool()
        seed.analyze(7)
        seed.save(self.path)
        memory = CacheWrites()
        worker = _ConsoleWorker((str(self.path), True), memory, set())
        try:
            self.path.chmod(stat.S_IREAD)
            worker._select(11)
            reader = worker.connection.acquire(self.path, write=False)
            with patch.object(worker, 'save', wraps=worker.save) as attempted:
                responses = tuple(worker.request('evaluate', (11, '1-40')))
                self.assertEqual(attempted.call_count, 1)
            self.assertEqual(len(responses), 41)
            self.assertTrue(all(row[-1] == 11 for row in responses[:-1]))
            self.assertEqual(worker.pending_disk, {11})
            self.assertIsNone(worker.connection._connection)
            self.assertIs(worker.connection.acquire(self.path, write=False), reader)
            self.assertIsNone(load_resident(self.path, (11, Limits())))
            self.assertIsNotNone(load_resident(None, (11, Limits()), _memory=memory))
            self.path.chmod(stat.S_IREAD | stat.S_IWRITE)
            result, = worker.request('leave', (11, True))
            self.assertEqual(result[-1], (11,))
            self.assertFalse(worker.pending_disk)
            self.assertIsNotNone(load_resident(self.path, (11, Limits())))
        finally:
            worker.close()
            memory.close()
            self.path.chmod(stat.S_IREAD | stat.S_IWRITE)

    def test_existing_wal_keeps_independent_handles_on_affected_sqlite(self):
        pool = Pool()
        pool._journal = Journal(True)
        pool.analyze(7)
        checkpoint(pool, self.path)
        with closing(sqlite3.connect(self.path)) as setup:
            self.assertEqual(setup.execute('PRAGMA journal_mode=WAL').fetchone(), ('wal',))

        with _CacheConnection(self.path) as connection:
            with patch('d0_sqlite._wal_reset_fixed', return_value=False):
                self.assertIsNotNone(load_resident(self.path, (7, Limits()), connection=connection))
                self.assertIsNone(connection._connection)
                self.assertIsNone(connection._reader)
                pool.analyze(11)
                checkpoint(pool, self.path, connection=connection)
                self.assertIsNone(connection._connection)
                self.assertIsNotNone(load_resident(self.path, (11, Limits()), connection=connection))
                self.assertIsNone(connection._reader)
            with closing(sqlite3.connect(self.path)) as outside:
                self.assertEqual(outside.execute('PRAGMA journal_mode').fetchone(), ('wal',))

        with _CacheConnection(self.path) as connection:
            with patch('d0_sqlite._wal_reset_fixed', return_value=True):
                handle = connection.acquire(self.path, write=True)
                self.assertEqual(handle.execute('PRAGMA synchronous').fetchone(), (2,))
                self.assertIsNotNone(load_resident(self.path, (11, Limits()), connection=connection))
                self.assertIsNot(handle, connection.acquire(self.path, write=False))

    def test_legacy_wal_transient_open_and_write_share_the_backoff(self):
        pool = Pool()
        pool._journal = Journal(True)
        pool.analyze(7)
        checkpoint(pool, self.path)
        pool.analyze(11)
        connect = sqlite3.connect
        with SqliteWindow(self.path) as window, closing(connect(self.path, timeout=0)) as peer:
            self.assertEqual(peer.execute('PRAGMA journal_mode=WAL').fetchone(), ('wal',))
            peer.execute('BEGIN IMMEDIATE')
            with (patch('d0_sqlite._wal_reset_fixed', return_value=False),
                  patch('d0_sqlite.monotonic', return_value=0.0) as clock,
                  patch('d0_sqlite.sqlite3.connect', wraps=connect) as opened):
                with self.assertRaisesRegex(sqlite3.OperationalError, 'database is locked'):
                    checkpoint(pool, self.path, connection=window)
                self.assertIsNone(window._connection)
                self.assertTrue(pool._journal)
                opened.assert_called_once()
                with self.assertRaises(_SqliteRetryPending):
                    checkpoint(pool, self.path, connection=window)
                opened.assert_called_once()
                peer.rollback()
                clock.return_value = 0.025
                self.assertGreater(checkpoint(pool, self.path, connection=window)['written_bytes'], 0)
                self.assertIsNotNone(load_resident(self.path, (11, Limits()), connection=window))
                self.assertIsNone(window._reader)
                self.assertIsNone(window._connection)
            self.assertFalse(pool._journal)

    def test_wal_full_is_explicit_and_requires_fixed_sqlite(self):
        with patch('d0_sqlite._wal_reset_fixed', return_value=False):
            with SqliteWindow(self.path, wal_full=True) as window:
                connection = window.acquire(self.path, write=True)
                self.assertEqual(connection.execute('PRAGMA journal_mode').fetchone(), ('delete',))

    def test_window_cleanup_preserves_an_error_from_the_body(self):
        with patch.object(SqliteWindow, 'close', side_effect=sqlite3.OperationalError('drain failed')):
            with self.assertRaisesRegex(ValueError, 'write failed'):
                with SqliteWindow(self.path, wal_full=True):
                    raise ValueError('write failed')
            with self.assertRaisesRegex(sqlite3.OperationalError, 'drain failed'):
                with SqliteWindow(self.path, wal_full=True):
                    pass

    @unittest.skipUnless(SqliteWindow.wal_full_available(), 'requires corrected SQLite')
    def test_wal_full_checkpoints_are_durable_and_drain_on_close(self):
        pool = Pool()
        pool._journal = Journal(True)
        with SqliteWindow(self.path, wal_full=True) as window:
            pool.analyze(7)
            self.assertGreater(checkpoint(pool, self.path, connection=window)['written_bytes'], 0)
            connection = window.acquire(self.path, write=True)
            self.assertEqual(connection.execute('PRAGMA synchronous').fetchone(), (2,))
            with closing(sqlite3.connect(self.path)) as peer:
                self.assertEqual(peer.execute('PRAGMA journal_mode').fetchone(), ('wal',))
                self.assertEqual(peer.execute('SELECT count(*) FROM l0_programs').fetchone(), (1,))
                peer.execute("CREATE TRIGGER fail_wal BEFORE INSERT ON l0_programs "
                             "BEGIN SELECT RAISE(ABORT,'retry wal'); END")
                pool.analyze(11)
                with self.assertRaisesRegex(sqlite3.IntegrityError, 'retry wal'):
                    checkpoint(pool, self.path, connection=window)
                self.assertTrue(pool._journal)
                self.assertEqual(peer.execute('SELECT count(*) FROM l0_programs').fetchone(), (1,))
                peer.execute('DROP TRIGGER fail_wal')
                self.assertGreater(checkpoint(pool, self.path, connection=window)['written_bytes'], 0)
                self.assertEqual(peer.execute('SELECT count(*) FROM l0_programs').fetchone(), (2,))
        with closing(sqlite3.connect(self.path)) as peer:
            self.assertEqual(peer.execute('PRAGMA journal_mode').fetchone(), ('delete',))
            self.assertEqual(peer.execute('PRAGMA quick_check').fetchone(), ('ok',))
        self.assertEqual({pid for pid, _ in load(self.path)._analyses}, {7, 11})

    @unittest.skipUnless(SqliteWindow.wal_full_available(), 'requires corrected SQLite')
    def test_wal_full_close_preserves_commits_with_pinned_reader(self):
        pool = Pool()
        pool._journal = Journal(True)
        with SqliteWindow(self.path, wal_full=True) as window:
            pool.analyze(7)
            checkpoint(pool, self.path, connection=window)
            with closing(sqlite3.connect(self.path, isolation_level=None)) as peer:
                peer.execute('BEGIN')
                self.assertEqual(peer.execute('SELECT count(*) FROM l0_programs').fetchone(), (1,))
                pool.analyze(11)
                checkpoint(pool, self.path, connection=window)
                window.close()
                self.assertEqual(peer.execute('PRAGMA journal_mode').fetchone(), ('wal',))
                self.assertEqual(peer.execute('SELECT count(*) FROM l0_programs').fetchone(), (1,))
                peer.rollback()
                self.assertEqual(peer.execute('SELECT count(*) FROM l0_programs').fetchone(), (2,))
                self.assertEqual(peer.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone(), (0, 0, 0))
                self.assertEqual(peer.execute('PRAGMA journal_mode=DELETE').fetchone(), ('delete',))

    def test_batch_closes_at_window_restart_and_eof(self):
        from console import _run

        rows = ['7\n1\n\n']*32
        rows.extend(('11\n1\n\n', '0\n', '13\n1\n'))
        closes = []
        original = _CacheConnection.close

        def close(owner):
            if owner._connection is not None:
                closes.append(owner._connection)
            original(owner)

        with patch.object(_CacheConnection, 'close', close), redirect_stdout(StringIO()):
            self.assertEqual(_run(self.path, StringIO(''.join(rows)), str(self.path)), 0)
        self.assertEqual(len(closes), 3)
        for handle in closes:
            with self.assertRaises(sqlite3.ProgrammingError):
                handle.execute('SELECT 1')
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode').fetchone(), ('delete',))
        self.assertFalse(self.path.with_name(self.path.name+'-journal').exists())
        self.assertFalse(self.path.with_name(self.path.name+'-wal').exists())
        self.assertEqual({pid for pid, _ in load(self.path)._analyses}, {7, 11, 13})

    @unittest.skipUnless(SqliteWindow.wal_full_available(), 'requires corrected SQLite')
    def test_batch_keeps_existing_wal_for_64_exits_and_preserves_it_at_eof(self):
        from console import _run

        pool = Pool()
        pool.analyze(7)
        pool.save(self.path)
        with closing(sqlite3.connect(self.path)) as setup:
            self.assertEqual(setup.execute('PRAGMA journal_mode=WAL').fetchone(), ('wal',))
        rows = ['7\n1\n\n']*64 + ['11\n2\n\n', '0\n', '13\n3\n']
        closes = []
        original = _CacheConnection.close

        def close(owner, **options):
            if owner._connection is not None:
                closes.append(owner._batch_pids)
            original(owner, **options)

        with patch.object(_CacheConnection, 'close', close), redirect_stdout(StringIO()):
            self.assertEqual(_run(self.path, StringIO(''.join(rows)), str(self.path)), 0)
        self.assertEqual(closes, [64, 1, 1])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode').fetchone(), ('wal',))
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone(), ('ok',))
        self.assertEqual({pid for pid, _ in load(self.path)._analyses}, {7, 11, 13})

    @unittest.skipUnless(SqliteWindow.wal_full_available(), 'requires corrected SQLite')
    def test_batch_wal_byte_threshold_drains_and_tolerates_a_pinned_reader(self):
        pool = Pool()
        pool._journal = Journal(True)
        pool.analyze(7)
        checkpoint(pool, self.path)
        with closing(sqlite3.connect(self.path)) as setup:
            self.assertEqual(setup.execute('PRAGMA journal_mode=WAL').fetchone(), ('wal',))
        with SqliteWindow(self.path) as window, patch.object(SqliteWindow, '_BATCH_WAL_BYTES', 1):
            handle = window.acquire(self.path, write=True)
            handle.execute('BEGIN')
            with self.assertRaisesRegex(RuntimeError, 'already has a transaction'):
                window.finish_batch_pid(final=True)
            self.assertTrue(handle.in_transaction)
            handle.rollback()
            with closing(sqlite3.connect(self.path, isolation_level=None)) as peer:
                peer.execute('BEGIN')
                self.assertEqual(peer.execute('SELECT count(*) FROM l0_programs').fetchone(), (1,))
                pool.analyze(11)
                self.assertGreater(checkpoint(pool, self.path, connection=window)['written_bytes'], 0)
                wal = self.path.with_name(self.path.name+'-wal')
                self.assertGreater(wal.stat().st_size, 0)
                window.finish_batch_pid()
                self.assertIs(window._connection, handle)
                self.assertEqual(window._wal_retry_pid, 17)
                self.assertEqual(peer.execute('SELECT count(*) FROM l0_programs').fetchone(), (1,))
                self.assertGreater(wal.stat().st_size, 0)
                peer.rollback()
                self.assertEqual(peer.execute('SELECT count(*) FROM l0_programs').fetchone(), (2,))
                pool.analyze(13)
                self.assertGreater(checkpoint(pool, self.path, connection=window)['written_bytes'], 0)
                for _ in range(16):
                    window.finish_batch_pid()
                self.assertIs(window._connection, handle)
                self.assertEqual(wal.stat().st_size, 0)
                self.assertEqual(peer.execute('SELECT count(*) FROM l0_programs').fetchone(), (3,))
                self.assertEqual(peer.execute('PRAGMA journal_mode').fetchone(), ('wal',))


if __name__ == '__main__':
    unittest.main()
