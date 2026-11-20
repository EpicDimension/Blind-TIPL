"""Request and lease semantics over a real SQLite file and spawned processes."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import multiprocessing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from pid_service.store import CapacityError, ConflictError, SQLiteStore


def compete(path, gate, output, kind, index):
    try:
        store = SQLiteStore(path)
        gate.wait(timeout=15)
        if kind == 'claim':
            job = store.claim(f'worker-{index}', 60)
        elif kind == 'same-key':
            job = store.submit('project', 'same', {'pid': '1'}, max_pending=1)
        else:
            job = store.submit('project', f'key-{index}', {'pid': str(index)}, max_pending=2)
        output.put(('job', job))
    except CapacityError:
        output.put(('capacity', None))
    except Exception as error:
        output.put(('error', repr(error)))


def claim_and_exit(path, output):
    store = SQLiteStore(path, clock=lambda: 100)
    output.send(store.claim('lost-worker', 10))
    output.close()
    os._exit(0)


class SQLiteStoreTests(unittest.TestCase):
    def setUp(self):
        build = Path(__file__).resolve().parents[1]/'build'
        build.mkdir(exist_ok=True)
        temporary = TemporaryDirectory(dir=build)
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)/'service.sqlite'
        self.now = 100
        self.store = SQLiteStore(self.path, clock=lambda: self.now)

    def test_trusted_schema_is_off_for_queue_connections_after_reopen(self):
        def trust(db):
            return db.execute('PRAGMA trusted_schema').fetchone()[0]

        job = self.store.submit('project', 'key', {'pid': '7'})
        for wal in (False, True):
            with self.subTest(wal=wal):
                store = SQLiteStore(self.path, wal=wal)
                with store._connection() as direct, store._read_connection() as reader:
                    self.assertEqual((trust(direct), trust(reader)), (0, 0))
                with store.readers(), store.writer(), store._read_connection() as pooled:
                    self.assertEqual(trust(pooled), 0)
                    self.assertEqual(store._writer.write('check pragma', trust, None), 0)
                    self.assertEqual(store.get('project', job['id']), job)

    def test_project_idempotency_and_capacity(self):
        payload = {'pid': str((1 << 200)+1), 'limits': {'depth': 2, 'deltas': 0}}
        first = self.store.submit('a', 'key', payload, max_pending=1)
        self.assertEqual((first['project'], first['state'], first['payload'], first['result']),
                         ('a', 'queued', payload, None))
        reordered = {'limits': {'deltas': 0, 'depth': 2}, 'pid': payload['pid']}
        self.assertEqual(self.store.submit('a', 'key', reordered, max_pending=0), first)
        with self.assertRaises(ConflictError):
            self.store.submit('a', 'key', {'pid': '2'}, max_pending=0)
        with self.assertRaises(CapacityError):
            self.store.submit('a', 'new', {'pid': '3'}, max_pending=1)
        other = self.store.submit('b', 'key', {'pid': '4'}, max_pending=1)
        self.assertNotEqual(first['id'], other['id'])
        self.assertIsNone(self.store.get('b', first['id']))
        self.assertIsNone(self.store.cancel('b', first['id']))
        running = self.store.claim('worker', 10, projects=('a',))
        self.now = 110
        with self.assertRaises(CapacityError):
            self.store.submit('a', 'new', {'pid': '3'}, max_pending=1)
        cancelled = self.store.cancel('a', first['id'])
        self.assertEqual(cancelled['state'], 'cancelled')
        self.assertTrue(all(cancelled[name] is None for name in ('attempt', 'worker', 'lease_until')))
        self.assertFalse(self.store.finish(running['id'], running['attempt'], 'succeeded', {}))
        self.assertEqual(self.store.cancel('a', first['id']), cancelled)
        self.assertEqual(self.store.submit('a', 'key', reordered, max_pending=0), cancelled)
        unkeyed = self.store.submit('a', None, payload, max_pending=1)
        other_unkeyed = self.store.submit('a', None, payload, max_pending=2)
        self.assertNotEqual(unkeyed['id'], other_unkeyed['id'])

    def test_reused_reader_releases_snapshot_and_closes_on_failure_and_exit(self):
        ticket = self.store.submit('project', None, {})
        store = self.store
        with store.readers():
            with store._read_connection() as reader:
                reader.execute('BEGIN')
                self.assertEqual(reader.execute('SELECT state FROM pid_service_requests').fetchone()[0], 'queued')
            self.assertFalse(reader.in_transaction)
            claimed = store.claim('worker', 10)
            with store._read_connection() as same:
                self.assertIs(same, reader)
                with self.assertRaisesRegex(sqlite3.OperationalError, 'readonly'):
                    same.execute("UPDATE pid_service_requests SET state='failed'")
                self.assertEqual(same.execute('SELECT state FROM pid_service_requests').fetchone()[0], 'running')
            self.assertTrue(store.finish(ticket['id'], claimed['attempt'], 'succeeded', {'result': 1}))
            with self.assertRaisesRegex(RuntimeError, 'broken reader'), store._read_connection() as failed:
                self.assertIs(failed, reader)
                raise RuntimeError('broken reader')
            with self.assertRaises(sqlite3.ProgrammingError):
                reader.execute('SELECT 1')
            with store._read_connection() as replacement:
                self.assertEqual(replacement.execute('SELECT state FROM pid_service_requests').fetchone()[0], 'succeeded')
        with self.assertRaises(sqlite3.ProgrammingError):
            replacement.execute('SELECT 1')

    def test_reader_pool_bounds_idle_handles_and_recovers_a_hot_journal(self):
        from contextlib import ExitStack
        from test_pid_service_cache import _leave_hot_journal

        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE backup_fixture(status, data)")
            db.executemany("INSERT INTO backup_fixture VALUES ('committed', zeroblob(?))", [(1 << 16,)] * 24)
        store = self.store
        with store.readers():
            # Fill several independent leases once; only eight can be retained.
            with ExitStack() as stack:
                leased = [stack.enter_context(store._read_connection()) for _ in range(12)]
                self.assertEqual(len(set(leased)), 12)
                self.assertEqual(leased[0].execute('SELECT COUNT(*) FROM backup_fixture').fetchone()[0], 24)
            self.assertEqual(len(store._readers._idle), 8)

            process = multiprocessing.get_context('spawn').Process(target=_leave_hot_journal, args=(self.path,))
            process.start()
            try:
                process.join(15)
            finally:
                if process.is_alive():
                    process.terminate()
                    process.join()
            self.assertEqual(process.exitcode, 0)
            journal = self.path.with_name(self.path.name + '-journal')
            self.assertTrue(journal.exists())
            with store._read_connection() as db:
                self.assertEqual(db.execute("SELECT status, count(*) FROM backup_fixture GROUP BY status").fetchall()[0][:],
                                 ('committed', 24))
            self.assertFalse(journal.exists())

    def test_expired_reader_releases_idle_file_without_another_request(self):
        from threading import Event
        from pid_service.store import _Readers

        released = Event()

        def connect(*, pooled):
            class Tracked(sqlite3.Connection):
                def close(self):
                    super().close()
                    released.set()
            db = sqlite3.connect(self.path, factory=Tracked, check_same_thread=False)
            return db

        with closing(_Readers(self.path, connect, idle_seconds=.05)) as pool:
            with pool.borrow() as first:
                first.execute('SELECT count(*) FROM pid_service_requests').fetchone()
            self.assertTrue(released.wait(2), 'idle reader was not closed by its deadline')
            with self.assertRaises(sqlite3.ProgrammingError):
                first.execute('SELECT 1')
            # No second borrow is needed to release the Win32 file handle.
            if os.name == 'nt':
                self.path.rename(self.path.with_suffix('.retired'))
            self.assertEqual(pool._idle, [])

    def test_close_retires_owned_reader_and_writer_handles(self):
        store = self.store
        with store.readers(), store.writer():
            store.submit('p', None, {})
            with store._read_connection() as idle:
                idle.execute('SELECT count(*) FROM pid_service_requests').fetchone()
            store.close()
            store.close()
            with self.assertRaises(sqlite3.ProgrammingError):
                idle.execute('SELECT 1')
            self.assertFalse(store._writer.thread.is_alive())
            self.assertFalse(store._readers._reaper.is_alive())
            retired = self.path.with_suffix('.retired')
            self.path.rename(retired)
            retired.rename(self.path)
        with store.readers():
            with store._read_connection() as active:
                store.close()
                self.assertEqual(active.execute('SELECT count(*) FROM pid_service_requests').fetchone()[0], 1)
            with self.assertRaises(sqlite3.ProgrammingError):
                active.execute('SELECT 1')

    def test_reader_pool_discards_idle_handles_if_queue_file_is_replaced(self):
        store = self.store
        old = store.submit('p', None, {})
        other = SQLiteStore(self.path.with_name('replacement.sqlite'))
        new = other.submit('p', None, {})
        with store.readers():
            with store._read_connection() as stale:
                self.assertIsNotNone(store._get(stale, 'p', old['id']))
            if os.name == 'nt':
                # Windows holds the open file against replacement. Simulate
                # the identity change and verify the stale handle is closed.
                with patch.object(store._readers, '_file_identity', return_value=object()):
                    self.assertIsNotNone(store.get_status('p', old['id']))
            else:
                other.path.replace(self.path)
                self.assertIsNone(store.get_status('p', old['id']))
                self.assertIsNotNone(store.get_status('p', new['id']))
            with self.assertRaises(sqlite3.ProgrammingError):
                stale.execute('SELECT 1')

    def test_fifo_preference_and_project_allow_list(self):
        first = self.store.submit('a', '1', {'pid': '1'})
        second = self.store.submit('b', '2', {'pid': '2'})
        third = self.store.submit('a', '3', {'pid': '3'})
        last = self.store.submit('c', '4', {'pid': '4'})
        claimed = self.store.claim('worker', 10, projects=('a', 'b'), preferred_project='b')
        self.assertEqual(claimed['id'], second['id'])
        for want in (first, third):
            claimed = self.store.claim('worker', 10, projects=('a', 'b'), preferred_project='b')
            self.assertEqual(claimed['id'], want['id'])
        self.assertIsNone(self.store.claim('worker', 10, projects=('a', 'b'), preferred_project='c'))
        self.assertEqual(self.store.claim('worker', 10, preferred_project='c')['id'], last['id'])

    def test_deadline_fences_heartbeat_and_finish_even_before_reclaim(self):
        job = self.store.submit('a', '1', {'pid': '1'})
        self.store.submit('a', '2', {'pid': '2'})
        first = self.store.claim('old', 10)
        id, attempt = first['id'], first['attempt']
        self.assertEqual((id, first['worker'], first['lease_until']), (job['id'], 'old', 110))
        self.now = 109
        self.assertTrue(self.store.heartbeat(id, attempt, 20))
        self.assertEqual(self.store.get('a', id)['lease_until'], 129)
        self.now = 129
        self.assertFalse(self.store.heartbeat(id, attempt, 20))
        self.assertFalse(self.store.finish(id, attempt, 'failed', {'reason': 'stale'}))
        retry = self.store.claim('new', 20)
        self.assertEqual(retry['id'], id)
        self.assertNotEqual(retry['attempt'], attempt)
        self.assertFalse(self.store.finish(id, attempt, 'succeeded', {'values': [1]}))
        self.assertTrue(self.store.finish(id, retry['attempt'], 'succeeded', {'values': [2]}))
        final = self.store.get('a', id)
        self.assertEqual((final['state'], final['result'], final['attempt']),
                         ('succeeded', {'values': [2]}, None))
        self.assertEqual(self.store.cancel('a', id), final)
        self.assertFalse(self.store.finish(id, retry['attempt'], 'failed', None))

    def test_batch_claim_skips_stale_candidates_and_fences_expired_lease(self):
        first, cancelled, last = [self.store.submit('a', None, {'pid': str(i)}) for i in range(3)]
        expired, = self.store.claim_many([('old', first['id'])], 10)
        self.now = 110
        self.assertEqual([row['id'] for row in self.store.waiting(3)],
                         [first['id'], cancelled['id'], last['id']])
        self.store.cancel('a', cancelled['id'])
        replacement, skipped, distinct = self.store.claim_many(
            [('w0', first['id']), ('w1', cancelled['id']), ('w2', last['id'])], 20)
        self.assertIsNone(skipped)
        self.assertEqual([replacement['worker'], distinct['worker']], ['w0', 'w2'])
        self.assertNotEqual(replacement['attempt'], expired['attempt'])
        self.assertFalse(self.store.finish(first['id'], expired['attempt'], 'failed', None))
        self.assertTrue(self.store.finish(first['id'], replacement['attempt'], 'succeeded', {}))
        self.assertEqual(self.store.waiting(3), [])

    def test_batch_claim_rejects_invalid_worker_without_claiming_any_job(self):
        first, second = [self.store.submit('a', None, {}) for _ in range(2)]
        for invalid in ('', None, 37):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'worker'):
                self.store.claim_many(iter([('valid', first['id']), (invalid, second['id'])]), 10)
        self.assertEqual([row['id'] for row in self.store.waiting(2)], [first['id'], second['id']])

    def test_waiting_writer_checks_expiry_inside_transaction(self):
        self.store.submit('a', '1', {'pid': '1'})
        first = self.store.claim('old', 10)
        entered = Event()
        connection = self.store._connection

        @contextmanager
        def observed():
            with connection() as db:
                def trace(sql):
                    if sql == 'BEGIN IMMEDIATE':
                        entered.set()
                db.set_trace_callback(trace)
                yield db

        with ThreadPoolExecutor(1) as executor, closing(sqlite3.connect(self.path)) as blocker:
            blocker.execute('BEGIN IMMEDIATE')
            with patch.object(self.store, '_connection', observed):
                future = executor.submit(self.store.finish, first['id'], first['attempt'], 'failed', None)
                try:
                    self.assertTrue(entered.wait(5))
                    self.now = 110
                finally:
                    blocker.rollback()
                self.assertFalse(future.result(timeout=5))

    def test_cancel_and_finish_publish_one_stable_terminal_row(self):
        clock = lambda: self.now
        other = SQLiteStore(self.path, clock=clock)
        job = self.store.submit('a', None, {'pid': '1'})
        id = job['id']
        attempt = self.store.claim('worker', 60)['attempt']
        with ThreadPoolExecutor(2) as workers:
            cancelled = workers.submit(self.store.cancel, 'a', id)
            finished = workers.submit(other.finish, id, attempt, 'succeeded', {'values': [7]})
            final = cancelled.result(timeout=5)
            self.assertEqual(final, self.store.get('a', id))
            self.assertEqual(final['state'], 'succeeded' if finished.result(timeout=5) else 'cancelled')
            self.assertEqual(self.store.cancel('a', id), final)

    def test_validation_does_not_publish_unserializable_jobs(self):
        for payload in ([], {'not_json': float('nan')}, {'not_json': float('inf')}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.store.submit('a', '1', payload)
        for cap in (True, -1, 2.5):
            with self.subTest(cap=cap), self.assertRaises(ValueError):
                self.store.submit('a', '1', {}, max_pending=cap)
        for lease in (True, 0, -1, float('nan'), float('inf'), 10**1000):
            with self.subTest(lease=type(lease)), self.assertRaises(ValueError):
                self.store.claim('worker', lease)
        self.assertIsNone(self.store.claim('worker', 1))

    def test_request_schema_does_not_modify_an_engine_cache(self):
        from d0 import Pool

        path = self.path.with_name('engine.sqlite')
        Pool().save(path)
        before = path.read_bytes()
        for wal in (False, True):
            with self.subTest(wal=wal), self.assertRaisesRegex(ValueError, 'separate database'):
                SQLiteStore(path, wal=wal)
        self.assertEqual(path.read_bytes(), before)

    def test_writer_honors_external_cancel_reclaim_and_durable_publish(self):
        for wal in (False, True):
            with self.subTest(wal=wal):
                self.now = 100
                path = self.path.with_name(f'writer-{wal}.sqlite')
                writer = SQLiteStore(path, wal=wal, clock=lambda: self.now)
                external = SQLiteStore(path, clock=lambda: self.now)
                with writer.writer():
                    with writer._connection() as db:
                        self.assertEqual(db.execute('PRAGMA journal_mode').fetchone()[0], 'wal' if wal else 'delete')
                        self.assertEqual(db.execute('PRAGMA synchronous').fetchone()[0], 2)
                    first = writer.submit('a', 'first', {'pid': '1'})
                    second = writer.submit('a', 'second', {'pid': '2'})
                    self.assertEqual(first, external.get('a', first['id']))
                    original, = writer.claim_many([('old', first['id'])], 10)
                    self.now = 110
                    reclaimed = external.claim('new', 10)
                    skipped, new = writer.claim_many([('slot', first['id']), ('slot', second['id'])], 10)
                    self.assertIsNone(skipped)
                    self.assertEqual(reclaimed['id'], first['id'])
                    self.assertFalse(writer.finish(first['id'], original['attempt'], 'succeeded', {}))
                    self.assertTrue(writer.finish(first['id'], reclaimed['attempt'], 'succeeded', {'values': [7]}))
                    self.assertEqual(external.get('a', first['id'])['result'], {'values': [7]})
                    external.cancel('a', second['id'])
                    self.assertFalse(writer.heartbeat(second['id'], new['attempt'], 10))
                    self.assertFalse(writer.finish(second['id'], new['attempt'], 'succeeded', {}))
                self.assertEqual(external.get('a', second['id'])['state'], 'cancelled')

    def test_writer_rolls_back_a_failed_statement_while_committing_its_batch(self):
        from pid_service.sqlite_writer import SQLiteWriter

        with self.store._connection() as db:
            db.execute("""CREATE TRIGGER fail_submit AFTER INSERT ON pid_service_requests
                WHEN NEW.request_key = 'bad' BEGIN
                SELECT RAISE(FAIL, 'failed admission'); END""")
        commit = SQLiteWriter._commit
        first_arrived, release = Event(), Event()
        sizes = []

        def held_first_commit(db, batch):
            if not sizes:
                first_arrived.set()
                if not release.wait(5):
                    raise RuntimeError('test did not release the first write')
            sizes.append(len(batch))
            commit(db, batch)

        with patch.object(SQLiteWriter, '_commit', staticmethod(held_first_commit)), self.store.writer(), \
                ThreadPoolExecutor(3) as clients:
            writer = self.store._writer
            first = clients.submit(self.store.submit, 'a', 'first', {})
            try:
                self.assertTrue(first_arrived.wait(5))
                bad = clients.submit(self.store.submit, 'a', 'bad', {})
                good = clients.submit(self.store.submit, 'a', 'good', {})
                with writer.available:
                    self.assertTrue(writer.available.wait_for(lambda: len(writer.pending) == 2, timeout=5))
            finally:
                release.set()
            expected = [first.result(timeout=5)['id'], good.result(timeout=5)['id']]
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'failed admission'):
                bad.result(timeout=5)
        self.assertEqual(sizes, [1, 2])
        self.assertEqual([row['id'] for row in self.store.waiting(10)], expected)

    def test_writer_commit_failure_publishes_nothing_and_can_retry(self):
        store = SQLiteStore(self.path, timeout=.02, clock=lambda: self.now)
        with store.writer(), closing(sqlite3.connect(self.path)) as reader:
            reader.execute('BEGIN')
            reader.execute('SELECT count(*) FROM pid_service_requests').fetchone()
            with self.assertRaisesRegex(sqlite3.OperationalError, 'locked'):
                store.submit('a', 'failed-commit', {'pid': '1'})
            reader.rollback()
            self.assertEqual(store.waiting(10), [])
            retried = store.submit('a', 'failed-commit', {'pid': '2'})
            self.assertEqual(self.store.get('a', retried['id'])['payload'], {'pid': '2'})

    def test_backup_of_open_wal_queue_contains_last_committed_result(self):
        from pid_service.backup import backup_queue

        store = SQLiteStore(self.path, wal=True)
        target = self.path.with_name('backup.sqlite')
        with store.writer():
            admitted = store.submit('a', None, {'pid': '17'})
            claimed, = store.claim_many([('slot', admitted['id'])], 60)
            self.assertTrue(store.finish(claimed['id'], claimed['attempt'], 'succeeded', {'values': [17]}))
            self.assertTrue(self.path.with_suffix('.sqlite-wal').exists())
            self.assertEqual(backup_queue(self.path, target), target)
            restored = SQLiteStore(target)
            with restored._connection() as db:
                self.assertEqual(db.execute('PRAGMA journal_mode').fetchone()[0], 'delete')
            self.assertEqual(restored.get('a', admitted['id'])['result'], {'values': [17]})

    def _compete(self, kind, count=6):
        ctx = multiprocessing.get_context('spawn')
        gate, output = ctx.Barrier(count), ctx.Queue()
        processes = []
        try:
            for i in range(count):
                process = ctx.Process(target=compete, args=(self.path, gate, output, kind, i))
                process.start()
                processes.append(process)
            results = [output.get(timeout=20) for _ in processes]
            self.assertFalse([r for r in results if r[0] == 'error'], results)
            for process in processes:
                process.join(10)
                self.assertEqual(process.exitcode, 0)
            return results
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(5)
                process.close()
            output.close()
            output.join_thread()

    def test_multiprocess_idempotency_and_project_capacity(self):
        existing = self._compete('same-key')
        self.assertEqual({kind for kind, _ in existing}, {'job'})
        self.assertEqual(len({job['id'] for _, job in existing}), 1)
        self.store.cancel('project', existing[0][1]['id'])
        admitted = self._compete('capacity')
        self.assertEqual(sum(kind == 'job' for kind, _ in admitted), 2)
        self.assertEqual(sum(kind == 'capacity' for kind, _ in admitted), 4)

    def test_multiprocess_claims_publish_each_id_at_most_once(self):
        ids = {self.store.submit('a', None, {'pid': str(i)})['id'] for i in range(5)}
        claims = self._compete('claim')
        jobs = [job for _, job in claims if job is not None]
        self.assertEqual(len(jobs), 5)
        self.assertEqual({job['id'] for job in jobs}, ids)
        self.assertEqual(len({job['attempt'] for job in jobs}), 5)

    def test_worker_exit_and_reopen_reclaims_durable_lease(self):
        job = self.store.submit('a', None, {'pid': '1'})
        ctx = multiprocessing.get_context('spawn')
        reader, output = ctx.Pipe(duplex=False)
        process = ctx.Process(target=claim_and_exit, args=(self.path, output))
        process.start()
        output.close()
        try:
            self.assertTrue(reader.poll(15))
            active = reader.recv()
            process.join(10)
            self.assertEqual(process.exitcode, 0)
        finally:
            reader.close()
            if process.is_alive():
                process.terminate()
                process.join(5)
            process.close()
        restarted = SQLiteStore(self.path, clock=lambda: self.now)
        self.assertEqual(restarted.get('a', job['id']), active)
        self.assertIsNone(restarted.claim('replacement', 10))
        self.now = 110
        replacement = restarted.claim('replacement', 10)
        self.assertEqual(replacement['id'], job['id'])
        self.assertNotEqual(replacement['attempt'], active['attempt'])
        self.assertTrue(restarted.finish(job['id'], replacement['attempt'], 'failed', {'reason': 'checked'}))
        self.assertEqual(SQLiteStore(self.path).get('a', job['id'])['result'], {'reason': 'checked'})


if __name__ == '__main__':
    unittest.main()
