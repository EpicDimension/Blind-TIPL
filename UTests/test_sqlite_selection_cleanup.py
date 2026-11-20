"""Bounded SQLite selection and connection cleanup regressions."""

import sys as _sys
from pathlib import Path as _Path

for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import closing
import gc
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from d0 import Pool
from d0_journal import Journal
from d0_sqlite import SqliteWindow, _program_key, checkpoint, load, load_resident, recover_recent, save
from d0_sqlite_selection import SelectionLimit, select
from pid import Limits, encode
from pid_worker import CacheWrites
from test_l0_generic_sqlite import RECURRENT


class SQLiteFixture(unittest.TestCase):
    def setUp(self):
        build = Path(__file__).resolve().parents[1] / 'build'
        build.mkdir(exist_ok=True)
        directory = TemporaryDirectory(dir=build, prefix='selection-cleanup-')
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'cache.sqlite'

    def seed(self):
        pool = Pool()
        pool.analyze(7).apply((3, 4))
        pool.save(self.path)
        return pool


class BoundedSelectionTests(SQLiteFixture):
    other = encode(RECURRENT)[0]
    limit = 256 << 10

    def setUp(self):
        super().setUp()
        pool = Pool()
        pool._journal = Journal(True)
        pool.analyze(self.other).parts[0].word.generic().run((7, 3, 0), 32)
        pool.analyze(7).apply((3, 4))
        with closing(CacheWrites()) as cache:
            checkpoint(pool, None, _memory=cache)
            self.image = cache.snapshot()
        pool.save(self.path)

    @staticmethod
    def owner(db, pid):
        return db.execute('SELECT value FROM l0_programs WHERE key=?',
                          (_program_key(pid, Limits()),)).fetchone()[0]

    def test_budget_requires_explicit_programs(self):
        for learned in (True, False):
            with self.subTest(learned=learned):
                with self.assertRaisesRegex(ValueError, 'selection byte budget requires programs'):
                    load(self.path, learned=learned, _max_selected_bytes=self.limit)
        self.assertEqual(load(self.path).stats()['analyses'], 2)
        self.assertEqual(load(self.path, programs=(), _max_selected_bytes=self.limit).stats()['analyses'], 0)

    def test_invalid_object_kind_is_not_a_recovery_quota_result(self):
        for program in (7, self.other):
            for value in (0, -1, 1.5, 'invalid'):
                with self.subTest(program=program, value=value), closing(CacheWrites(self.image)) as cache:
                    db = cache.connection
                    db.execute('UPDATE d0_objects SET kind=? WHERE id=?',
                               (value, self.owner(db, program)))
                    with self.assertRaisesRegex(ValueError, 'invalid D0 cache object') as caught:
                        recover_recent(cache, 7, (self.other,), Limits())
                    self.assertNotIsInstance(caught.exception, SelectionLimit)
                    self.assertFalse(cache.in_transaction)

    def test_nonblob_payloads_are_format_errors_before_quota(self):
        for column in ('hash', 'data'):
            for payload in (12345, 'x' * (self.limit + 1)):
                with self.subTest(column=column, payload_type=type(payload)), closing(CacheWrites(self.image)) as cache:
                    db = cache.connection
                    db.execute(f'UPDATE d0_objects SET {column}=? WHERE id=?',
                               (payload, self.owner(db, self.other)))
                    message = 'invalid D0 cache object hash' if column == 'hash' else 'expected a D0 cache BLOB'
                    with self.assertRaisesRegex(ValueError, message):
                        recover_recent(cache, 7, (self.other,), Limits())
                    self.assertFalse(cache.in_transaction)

    def test_nonblob_entry_keys_values_and_runtime_values(self):
        mutations = (
            ('INSERT INTO d0_entries VALUES(?,250,?,?)', (12345, b'x')),
            ('INSERT INTO d0_entries VALUES(?,250,?,?)', (b'x', 12345)),
            ('UPDATE l0_runtime SET value=? WHERE key=\'ledger\'', (12345,)),
            ('UPDATE l0_runtime SET value=? WHERE key=\'ledger\'', ('x' * (self.limit + 1),)),
        )
        for statement, arguments in mutations:
            with self.subTest(statement=statement), closing(CacheWrites(self.image)) as cache:
                db = cache.connection
                if statement.startswith('INSERT'):
                    arguments = (self.owner(db, self.other), *arguments)
                self.assertEqual(db.execute(statement, arguments).rowcount, 1)
                with self.assertRaisesRegex(ValueError, 'expected a D0 cache BLOB'):
                    recover_recent(cache, 7, (self.other,), Limits())
                self.assertFalse(cache.in_transaction)

    def test_runtime_limit_closes_partial_query_before_database(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            updated = db.execute("UPDATE l0_runtime SET value=zeroblob(?) WHERE key='ledger'", (2*self.limit,))
            self.assertEqual(updated.rowcount, 1)

        with patch.object(_sys, 'unraisablehook') as unraisable:
            with self.assertRaises(SelectionLimit):
                load(self.path, programs=(7, self.other), _max_selected_bytes=self.limit)
            gc.collect()
            unraisable.assert_not_called()

    def test_foreign_objects_remain_opaque_and_consume_only_row_budget(self):
        with closing(sqlite3.connect(self.path)) as db:
            owner = self.owner(db, 7)
            db.execute('UPDATE d0_objects SET kind=99,hash=12345,data=? WHERE id=?',
                       ('x' * (self.limit + 1), owner))
            key = _program_key(7, Limits())
            objects, entries, _, remaining = select(db, {key}, True, max_bytes=64)
            self.assertEqual(objects, {owner: (99, None)})
            self.assertEqual((entries, remaining), ([], 0))
            with self.assertRaises(SelectionLimit):
                select(db, {key}, True, max_bytes=63)

    def test_typed_oversized_rows_still_use_the_selection_limit(self):
        with self.assertRaises(SelectionLimit):
            load(self.path, programs=(7,), _max_selected_bytes=1)
        self.assertEqual(load(self.path, programs=(7,), _max_selected_bytes=self.limit).stats()['analyses'], 1)
        with closing(CacheWrites(self.image)) as cache:
            db = cache.connection
            owner = self.owner(db, self.other)
            db.execute('INSERT INTO d0_entries VALUES(?,250,?,zeroblob(?))',
                       (owner, b'oversized', self.limit))
            with self.assertRaises(SelectionLimit):
                load(None, programs=(7, self.other), _memory=cache, _max_selected_bytes=self.limit)
            pool = recover_recent(cache, 7, (self.other,), Limits())
            self.assertEqual({pid for pid, _ in pool._analyses}, {7})
            self.assertEqual(pool.analyze(7).apply((3, 4)), (0, 7))


class _FailedClose(sqlite3.Connection):
    def close(self):
        super().close()
        raise sqlite3.OperationalError('secondary close failure')


class _FailedRollback(sqlite3.Connection):
    def rollback(self):
        raise sqlite3.OperationalError('secondary rollback failure')


class _FailedRollbackAndClose(_FailedRollback, _FailedClose):
    pass


class _FailedOpenAndClose(_FailedClose):
    def execute(self, sql, parameters=()):
        if sql == 'PRAGMA journal_mode':
            raise sqlite3.OperationalError('primary connection setup failure')
        return super().execute(sql, parameters)


class SQLiteCleanupTests(SQLiteFixture):
    def failing_connect(self, connection_class):
        connect = sqlite3.connect
        return patch('d0_sqlite.sqlite3.connect',
                     side_effect=lambda *args, **kw: connect(*args, factory=connection_class, **kw))

    def assert_close_note(self, error):
        if hasattr(error, 'add_note'):
            self.assertIn('secondary close failure', ' '.join(error.__notes__))

    def test_owned_save_preserves_primary_error_on_close_failure(self):
        pool = self.seed()
        primary = sqlite3.IntegrityError('primary save failure')
        with self.failing_connect(_FailedClose), patch('d0_sqlite._metadata', side_effect=primary):
            with self.assertRaises(sqlite3.IntegrityError) as caught:
                pool.save(self.path)
        self.assertIs(caught.exception, primary)
        self.assert_close_note(primary)
        self.assertEqual(load(self.path).analyze(7).apply((3, 4)), (0, 7))

    def test_owned_load_preserves_translated_primary_error_on_close_failure(self):
        self.seed()
        primary = sqlite3.OperationalError('primary read failure')
        with self.failing_connect(_FailedClose), patch('d0_sqlite._metadata', side_effect=primary):
            with self.assertRaisesRegex(ValueError, 'invalid D0 SQLite cache') as caught:
                load(self.path)
        self.assertIs(caught.exception.__cause__, primary)
        self.assert_close_note(caught.exception)

    def test_close_only_failure_surfaces_even_inside_an_outer_handler(self):
        self.seed()
        try:
            raise OSError('external handled error')
        except OSError:
            with self.failing_connect(_FailedClose):
                with self.assertRaisesRegex(sqlite3.OperationalError, 'secondary close failure'):
                    load(self.path)

    def test_borrowed_read_keeps_primary_error_if_rollback_and_close_fail(self):
        self.seed()
        primary = sqlite3.OperationalError('primary read failure')
        with SqliteWindow(self.path) as window:
            writer = window.acquire(self.path, write=True)
            with self.failing_connect(_FailedRollbackAndClose):
                reader = window.acquire(self.path, write=False)
            with patch('d0_sqlite_selection.select', side_effect=primary):
                with self.assertRaisesRegex(ValueError, 'invalid D0 SQLite cache') as caught:
                    load(self.path, programs=(7,), connection=window)
            self.assertIs(caught.exception.__cause__, primary)
            self.assert_close_note(caught.exception)
            self.assertIs(window.acquire(self.path, write=True), writer)
            self.assertIsNot(window.acquire(self.path, write=False), reader)

    def test_borrowed_read_without_a_match_reports_rollback_before_close_error(self):
        self.seed()
        with SqliteWindow(self.path) as window:
            with self.failing_connect(_FailedRollbackAndClose):
                reader = window.acquire(self.path, write=False)
            with self.assertRaisesRegex(sqlite3.OperationalError, 'secondary rollback failure') as caught:
                load_resident(self.path, (11, Limits()), connection=window)
            self.assert_close_note(caught.exception)
            self.assertIsNot(window.acquire(self.path, write=False), reader)

    def test_borrowed_write_keeps_primary_error_if_discard_close_fails(self):
        pool = self.seed()
        primary = sqlite3.OperationalError('attempt to write a readonly database')
        with SqliteWindow(self.path) as window:
            reader = window.acquire(self.path, write=False)
            with self.failing_connect(_FailedClose):
                writer = window.acquire(self.path, write=True)
            with patch('d0_sqlite._metadata', side_effect=primary):
                with self.assertRaises(sqlite3.OperationalError) as caught:
                    save(pool, self.path, connection=window)
            self.assertIs(caught.exception, primary)
            self.assert_close_note(primary)
            self.assertIs(window.acquire(self.path, write=False), reader)
            self.assertIsNot(window.acquire(self.path, write=True), writer)

    def test_connection_setup_keeps_primary_error_if_close_fails(self):
        self.seed()
        with SqliteWindow(self.path) as window:
            reader = window.acquire(self.path, write=False)
            with self.failing_connect(_FailedOpenAndClose), self.assertRaisesRegex(
                    sqlite3.OperationalError, 'primary connection setup failure') as caught:
                window.acquire(self.path, write=True)
            self.assert_close_note(caught.exception)
            self.assertIs(window.acquire(self.path, write=False), reader)

    def test_window_keeps_first_close_failure_and_attempts_both_handles(self):
        window = SqliteWindow(self.path)
        first = sqlite3.OperationalError('first reader close failure')
        reader = Mock()
        reader.close.side_effect = first
        writer = Mock()
        writer.close.side_effect = sqlite3.OperationalError('secondary close failure')
        window._reader, window._connection = reader, writer
        with self.assertRaises(sqlite3.OperationalError) as caught:
            window.close()
        self.assertIs(caught.exception, first)
        self.assert_close_note(first)
        writer.close.assert_called_once_with()
        reader.close.assert_called_once_with()
        window.close()

    def discard_wal_writer(self, pool, window):
        with self.failing_connect(_FailedRollback):
            writer = window.acquire(self.path, write=True)
        self.assertEqual(writer.execute('PRAGMA journal_mode').fetchone(), ('wal',))
        with patch('d0_sqlite._metadata', side_effect=sqlite3.IntegrityError('primary failure')):
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'primary failure'):
                save(pool, self.path, connection=window)
        with self.assertRaises(sqlite3.ProgrammingError):
            writer.execute('SELECT 1')

    def test_discarded_wal_writer_is_drained_at_window_close(self):
        pool = self.seed()
        with patch('d0_sqlite._wal_reset_fixed', return_value=True), SqliteWindow(self.path, wal_full=True) as window:
            self.discard_wal_writer(pool, window)
            reader = window.acquire(self.path, write=False)
            self.assertEqual(reader.execute('PRAGMA journal_mode').fetchone(), ('wal',))
            self.assertEqual(load(self.path, connection=window).analyze(7).apply((3, 4)), (0, 7))
            self.assertIs(window.acquire(self.path, write=False), reader)
        with closing(sqlite3.connect(self.path)) as reopened:
            self.assertEqual(reopened.execute('PRAGMA journal_mode').fetchone(), ('delete',))

    def test_window_never_changes_a_replacement_files_journal(self):
        pool = self.seed()
        with patch('d0_sqlite._wal_reset_fixed', return_value=True), SqliteWindow(self.path, wal_full=True) as window:
            self.discard_wal_writer(pool, window)
            replacement = self.path.with_name('replacement.sqlite')
            with closing(sqlite3.connect(replacement)) as db:
                db.execute('CREATE TABLE witness(data INTEGER)')
                db.execute('PRAGMA journal_mode=WAL')
            identity = replacement.stat().st_ino
            replacement.replace(self.path)
        self.assertEqual(self.path.stat().st_ino, identity)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode').fetchone(), ('wal',))

    def test_discarded_writer_close_respects_an_external_pinned_reader(self):
        pool = self.seed()
        with patch('d0_sqlite._wal_reset_fixed', return_value=True), SqliteWindow(self.path, wal_full=True) as window:
            self.discard_wal_writer(pool, window)
            with closing(sqlite3.connect(self.path, timeout=0)) as peer:
                peer.execute('BEGIN')
                prior = peer.execute('SELECT key,value FROM l0_programs').fetchall()
                window.close()
                self.assertEqual(peer.execute('SELECT key,value FROM l0_programs').fetchall(), prior)
                self.assertEqual(peer.execute('PRAGMA journal_mode').fetchone(), ('wal',))
                peer.rollback()

    def test_console_leave_preserves_sqlite_primary_when_close_also_fails(self):
        from console import _ConsoleWorker

        primary = sqlite3.OperationalError('primary checkpoint failure')
        worker = SimpleNamespace(path=self.path, _save=Mock(side_effect=primary),
                                 close=Mock(side_effect=OSError('secondary close failure')))
        with self.assertRaisesRegex(RuntimeError, 'SQLite: primary checkpoint failure') as caught:
            _ConsoleWorker._leave(worker, 7, False)
        self.assertIs(caught.exception.__cause__, primary)
        self.assert_close_note(primary)
        worker.close.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
