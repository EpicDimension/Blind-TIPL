"""Transactions on a handle shared by successive explicit SQLite operations."""

from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from d0 import Pool
from d0_journal import Journal
from d0_sqlite import SqliteWindow, _CacheConnection, checkpoint, load, load_resident
from pid import Limits


class CacheConnectionTests(unittest.TestCase):
    def setUp(self):
        build = Path(__file__).resolve().parent/'build'
        build.mkdir(exist_ok=True)
        directory = TemporaryDirectory(dir=build, prefix='cache-connection-')
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)/'cache.sqlite'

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
                opened.assert_called_once()
            handle = connection.acquire(self.path, write=True)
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
            with patch('d0_sqlite_selection.select', side_effect=ValueError('invalid')):
                with self.assertRaisesRegex(ValueError, 'invalid'):
                    load_resident(self.path, (7, Limits()), connection=connection)
            self.assertFalse(handle.in_transaction)
            self.assertIsNotNone(load_resident(self.path, (7, Limits()), connection=connection))
            with self.assertRaisesRegex(ValueError, 'different cache file'):
                connection.acquire(self.path.with_name('another.sqlite'), write=True)

    def test_readonly_fallback_reopens_for_a_write(self):
        pool = Pool()
        pool._journal = Journal(True)
        pool.analyze(7)
        checkpoint(pool, self.path)
        connect = sqlite3.connect

        def reject_read_write(path, *args, **kwargs):
            if isinstance(path, str) and path.endswith('?mode=rw'):
                raise sqlite3.OperationalError('read-only permission')
            return connect(path, *args, **kwargs)

        with _CacheConnection(self.path) as connection:
            with patch('d0_sqlite.sqlite3.connect', side_effect=reject_read_write) as opened:
                self.assertIsNotNone(load_resident(self.path, (7, Limits()), connection=connection))
                self.assertEqual(opened.call_count, 2)
            readonly = connection.acquire(self.path, write=False)
            with self.assertRaises(sqlite3.OperationalError):
                readonly.execute('CREATE TABLE should_not_exist(x)')
            pool.analyze(11)
            checkpoint(pool, self.path, connection=connection)
            with self.assertRaises(sqlite3.ProgrammingError):
                readonly.execute('SELECT 1')
            self.assertIsNotNone(load_resident(self.path, (11, Limits()), connection=connection))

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
                pool.analyze(11)
                checkpoint(pool, self.path, connection=connection)
                self.assertIsNone(connection._connection)
                self.assertIsNotNone(load_resident(self.path, (11, Limits()), connection=connection))
            with closing(sqlite3.connect(self.path)) as outside:
                self.assertEqual(outside.execute('PRAGMA journal_mode').fetchone(), ('wal',))

        with _CacheConnection(self.path) as connection:
            with patch('d0_sqlite._wal_reset_fixed', return_value=True):
                handle = connection.acquire(self.path, write=True)
                self.assertEqual(handle.execute('PRAGMA synchronous').fetchone(), (2,))
                self.assertIsNotNone(load_resident(self.path, (11, Limits()), connection=connection))
                self.assertIs(handle, connection.acquire(self.path, write=False))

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
