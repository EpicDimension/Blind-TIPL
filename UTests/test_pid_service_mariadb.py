"""Optional integration tests use PID_TEST_MARIADB_JSON connection options for a test database."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import json
import multiprocessing
import os
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from lifetime import start_worker
from pid_service.mariadb import MariaDBStore, _digest, _now
from pid_service.result_pages import INDEX_THRESHOLD, STRIDE, encode_indexed_result, slice_result
from pid_service.runtime import WorkerOptions, Workers
from pid_service.store import CapacityError, ConflictError


def _submit_concurrently(options, project, index, ready, results):
    store = MariaDBStore(**options)
    if not ready.wait(30):
        raise RuntimeError('MariaDB test did not start')
    common = store.submit(project, 'same key', {'n': '100000000000000000000'}, max_pending=3)
    try:
        own = store.submit(project, f'key-{index}', {'index': index}, max_pending=3)['id']
    except CapacityError:
        own = None
    results.put((common['id'], own))


def _claim_concurrently(options, project, index, ready, results):
    store = MariaDBStore(**options)
    if not ready.wait(30):
        raise RuntimeError('MariaDB test did not start')
    jobs = []
    while job := store.claim(f'worker-{index}', 120, projects=(project,)):
        if not store.finish(job['id'], job['attempt'], 'succeeded', {'ok': True}):
            raise RuntimeError('worker lost a live lease')
        jobs.append(job['id'])
    results.put(jobs)


class MariaDBAdapterTests(unittest.TestCase):
    def test_connector_is_optional_even_when_the_module_is_imported(self):
        with patch.dict(sys.modules, {'mariadb': None}):
            with self.assertRaisesRegex(RuntimeError, 'Connector/Python'):
                MariaDBStore(database='unused')

    def _adapter(self, *connections):
        schema = Mock()
        connections = connections or (Mock(),)
        schema.cursor.return_value.fetchall.return_value = [{'storage_engine': 'InnoDB'}] * 3
        return MariaDBStore(connect=Mock(side_effect=(schema, *connections))), connections[0]

    def test_transition_locks_row_and_checks_clock_after_lock(self):
        store, db = self._adapter()
        cursor = db.cursor.return_value
        cursor.fetchone.side_effect = [
            {'state': 'running', 'attempt': b'a', 'lease_until': 110.0}, {'now_us': 100_000_000}]
        self.assertTrue(store.heartbeat('i', 'a', 10))
        statements = cursor.execute.call_args_list
        self.assertIn('FOR UPDATE', statements[2].args[0])
        self.assertIn('UTC_TIMESTAMP', statements[3].args[0])
        self.assertEqual(statements[4].args[1], (110.0, 100.0, b'i'))
        db.commit.assert_called_once()
        db.rollback.assert_not_called()
        cursor.close.assert_called_once()
        db.close.assert_called_once()

    def test_capacity_failure_rolls_back_project_transaction(self):
        store, db = self._adapter()
        cursor = db.cursor.return_value
        cursor.fetchone.return_value = {'pending': 0}
        with self.assertRaises(CapacityError):
            store.submit('p', None, {}, max_pending=0)
        self.assertIn('ON DUPLICATE KEY UPDATE', cursor.execute.call_args_list[2].args[0])
        db.rollback.assert_called_once()
        db.commit.assert_not_called()
        db.close.assert_called_once()

    def test_only_a_confirmed_precommit_deadlock_retries_submit_once(self):
        for phase in ('statement', 'again', 'commit', 'rollback', 'lock wait', 'connection'):
            with self.subTest(phase=phase):
                first, retry = Mock(), Mock()
                store, _ = self._adapter(first, retry)
                failure = RuntimeError(phase)
                failure.errno = {'lock wait': 1205, 'connection': 2013}.get(phase, 1213)
                returned = dict(id=b'i', project=b'p', state='queued', payload=b'{}', result=None,
                                attempt=None, worker=None, lease_until=None, created_at=1., updated_at=1.)
                for db in (first, retry):
                    db.cursor.return_value.fetchone.side_effect = ({'now_us': 1_000_000}, returned)

                def write(query, *parameters):
                    if query.startswith('INSERT INTO pid_service_requests'):
                        raise failure

                if phase == 'commit':
                    first.commit.side_effect = failure
                else:
                    first.cursor.return_value.execute.side_effect = write
                if phase == 'again':
                    retry.cursor.return_value.execute.side_effect = write
                if phase == 'rollback':
                    first.rollback.side_effect = OSError('connection lost during rollback')

                if phase == 'statement':
                    self.assertEqual(store.submit('p', None, {})['id'], 'i')
                    retry.commit.assert_called_once()
                else:
                    with self.assertRaises(RuntimeError) as caught:
                        store.submit('p', None, {})
                    self.assertIs(caught.exception, failure)
                    retry.commit.assert_not_called()
                first.rollback.assert_called_once()
                if phase == 'again':
                    retry.rollback.assert_called_once()
                self.assertEqual(store._connect.call_count, 3 if phase in ('statement', 'again') else 2)

    def test_claim_reselects_after_a_racing_worker_takes_the_row(self):
        first, second = Mock(), Mock()
        store, _ = self._adapter(first, second)
        first.cursor.return_value.fetchone.side_effect = [
            {'now_us': 100_000_000}, {'id': b'first'},
            {'state': 'running', 'lease_until': 200.0}, {'now_us': 101_000_000}]
        returned = dict(id=b'second', project=b'p', state='running', payload=b'{}', attempt=b'attempt',
                        result=None, worker=b'w', lease_until=113.0, created_at=99.0, updated_at=103.0)
        second.cursor.return_value.fetchone.side_effect = [
            {'now_us': 102_000_000}, {'id': b'second'}, {'state': 'queued'},
            {'now_us': 103_000_000}, returned]
        self.assertEqual(store.claim('w', 10, projects=('p',), preferred_project='p')['id'], 'second')
        self.assertFalse(any(call.args[0].startswith('UPDATE') for call in first.cursor.return_value.execute.call_args_list))
        update = second.cursor.return_value.execute.call_args_list[-2]
        self.assertTrue(update.args[0].startswith('UPDATE'))
        self.assertEqual(update.args[1][1:], (b'w', 113.0, 103.0, b'second'))
        first.close.assert_called_once()
        second.commit.assert_called_once()

    def test_batch_claim_validates_workers_before_connecting(self):
        store, _ = self._adapter()
        for invalid in ('', None, 37):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'worker'):
                store.claim_many(iter([('valid', 'one'), (invalid, 'two')]), 10)
        store._connect.assert_called_once()

    def test_batch_claim_locks_by_id_and_returns_assignment_order(self):
        store, db = self._adapter()
        cursor = db.cursor.return_value

        def job(id, worker):
            return dict(id=id, worker=worker, project=b'p', state='running',
                        payload=b'{}', attempt=b'attempt', result=None, lease_until=110.0,
                        created_at=99.0, updated_at=100.0)

        now = {'now_us': 100_000_000}
        cursor.fetchone.side_effect = [
            None, now,
            {'state': 'queued'}, now, job(b'one', b'w1'),
            {'state': 'queued'}, now, job(b'two', b'w2'),
        ]
        jobs = store.claim_many([('w2', 'two'), ('w0', 'missing'), ('w1', 'one')], 10)
        locks = [call.args[1][0] for call in cursor.execute.call_args_list if 'FOR UPDATE' in call.args[0]]
        self.assertEqual(locks, [b'missing', b'one', b'two'])
        self.assertEqual([(j['id'], j['worker']) if j else None for j in jobs],
                         [('two', 'w2'), None, ('one', 'w1')])
        db.commit.assert_called_once()

    def test_legacy_index_swallows_only_lock_errors(self):
        class DatabaseError(Exception):
            def __init__(self, errno):
                self.errno = errno

        result = {'stdout': '8' * INDEX_THRESHOLD, 'stderr': '', 'returncode': 0}
        encoded, _ = encode_indexed_result(result)
        for errno in (1205, 1213, 1064):
            with self.subTest(errno=errno):
                read, write = Mock(), Mock()
                read.cursor.return_value.fetchone.return_value = {
                    'id': b'i', 'project': b'p', 'state': 'succeeded',
                    'page_index': None, 'result': encoded.encode('ascii'),
                }

                def execute(query, *parameters):
                    if query.startswith('INSERT'):
                        raise DatabaseError(errno)

                write.cursor.return_value.execute.side_effect = execute
                store, _ = self._adapter(read, write)

                def page():
                    return store.get_result_page('p', 'i', stdout_offset=0, stderr_offset=None, limit=4)

                if errno == 1064:
                    with self.assertRaises(DatabaseError):
                        page()
                else:
                    self.assertEqual(page()['result'], slice_result(result, 0, None, 4))
                write.rollback.assert_called_once()
                write.commit.assert_not_called()

    def test_page_query_only_transfers_the_index_and_binary_ranges(self):
        store, db = self._adapter()
        cursor = db.cursor.return_value
        result = {'stdout': '7' * (STRIDE - 1) + '🙂\0' + '8' * INDEX_THRESHOLD,
                  'stderr': 'é\n', 'returncode': 2, 'reason': 'script'}
        encoded, index = encode_indexed_result(result)
        pending = dict(id=b'i', project=b'p', state='failed', page_index=index, result=None)

        def row():
            statement, parameters = cursor.execute.call_args.args
            if 'SUBSTRING' not in statement:
                self.assertIn('CASE WHEN pages.page_index IS NULL', statement)
                self.assertEqual(parameters, (b'i', b'p'))
                return dict(pending)
            id, project = parameters[-2:]
            self.assertEqual((id, project), (b'i', b'p'))
            fragments = {}
            for name, start, count in zip(
                (name for name in ('stdout', 'stderr') if f' AS {name}' in statement),
                parameters[:-2:2], parameters[1:-2:2], strict=True,
            ):
                self.assertLess(count, len(encoded))
                fragments[name] = encoded[start - 1:start - 1 + count].encode('ascii')
            return fragments

        cursor.fetchone.side_effect = row
        store._connect.side_effect = None
        store._connect.return_value = db
        start = STRIDE - 2
        for stdout_offset, stderr_offset, queries in ((start, 0, 2), (start, None, 2), (None, 1, 2),
                                                       (None, 900, 1)):
            with self.subTest(stdout=stdout_offset, stderr=stderr_offset):
                cursor.execute.reset_mock()
                page = store.get_result_page('p', 'i', stdout_offset=stdout_offset,
                                             stderr_offset=stderr_offset, limit=5)
                self.assertEqual(page['result'], slice_result(result, stdout_offset, stderr_offset, 5))
                self.assertEqual(page['id'], 'i')
                self.assertEqual(cursor.execute.call_count, queries)

    def test_compact_page_projects_minimum_sql_and_keeps_racing_completion(self):
        result = {'stdout': '8' * INDEX_THRESHOLD, 'stderr': '', 'returncode': 0}
        encoded, _ = encode_indexed_result(result)
        for initial in ('succeeded', 'running', 'queued'):
            with self.subTest(initial=initial):
                store, db = self._adapter()
                cursor = db.cursor.return_value
                terminal = dict(id=b'i', project=b'p', state='succeeded',
                                page_index=None, result=encoded.encode('ascii'))
                active = dict(terminal, state=initial, result=None)
                rows = [terminal] if initial == 'succeeded' else [active, terminal]
                cursor.fetchone.side_effect = [dict(row) for row in rows]
                with patch.object(store, '_index_legacy_result'):
                    page = store.get_result_page('p', 'i', stdout_offset=0, stderr_offset=None,
                                                 limit=4, include_terminal_status=False)
                self.assertEqual(set(page), {'id', 'project', 'state', 'result'})
                self.assertEqual(page['result'], slice_result(result, 0, None, 4))
                first = cursor.execute.call_args_list[0].args[0]
                self.assertTrue(first.startswith('SELECT id, project, state, pages.page_index, '))
                self.assertNotIn('lease_until', first)
                self.assertEqual(cursor.execute.call_count, len(rows))
                if initial != 'succeeded':
                    self.assertIn('created_at', cursor.execute.call_args_list[1].args[0])

    def test_finish_inserts_a_page_index_only_under_a_live_lease(self):
        rejected, accepted = Mock(), Mock()
        store, _ = self._adapter(rejected, accepted)
        rejected.cursor.return_value.fetchone.return_value = {
            'state': 'running', 'attempt': b'old', 'lease_until': 110.0}
        cursor = accepted.cursor.return_value
        cursor.fetchone.side_effect = [
            {'state': 'running', 'attempt': b'live', 'lease_until': 110.0},
            {'now_us': 100_000_000},
        ]
        result = {'stdout': '7' * INDEX_THRESHOLD, 'stderr': '', 'returncode': 0}
        self.assertFalse(store.finish('i', 'gone', 'succeeded', result))
        self.assertFalse(any(call.args[0].startswith(('INSERT', 'UPDATE'))
                             for call in rejected.cursor.return_value.execute.call_args_list))
        self.assertTrue(store.finish('i', 'live', 'succeeded', result))
        writes = [call.args for call in cursor.execute.call_args_list
                  if call.args[0].startswith(('INSERT', 'UPDATE'))]
        self.assertEqual(len(writes), 2)
        self.assertIn('UPDATE pid_service_requests SET', writes[0][0])
        self.assertIn('INSERT INTO pid_service_result_pages', writes[1][0])
        self.assertEqual(writes[1][1][0], b'i')


@unittest.skipUnless(os.environ.get('PID_TEST_MARIADB_JSON'), 'MariaDB test database not configured')
class MariaDBIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.options = json.loads(os.environ['PID_TEST_MARIADB_JSON'])
        for parameter, default in (('connect_timeout', 5), ('read_timeout', 10), ('write_timeout', 5)):
            self.options.setdefault(parameter, default)
        self.store = MariaDBStore(**self.options)
        self.projects = []
        self.addCleanup(self._clean_requests)

    def _project(self, suffix=''):
        project = f'pid-test-{uuid4().hex}{suffix}'
        self.projects.append(project)
        return project

    def _clean_requests(self):
        with self.store._transaction() as cursor:
            for project in self.projects:
                data = project.encode()
                cursor.execute('DELETE FROM pid_service_requests WHERE project_digest=? AND project=?',
                               (_digest(data), data))
                cursor.execute('DELETE FROM pid_service_projects WHERE digest=?', (_digest(data),))

    def _parallel(self, target, project, workers):
        ctx = multiprocessing.get_context('spawn')
        ready, results = ctx.Event(), ctx.Queue()
        processes = []
        try:
            for index in range(workers):
                process = ctx.Process(target=target, args=(self.options, project, index, ready, results))
                process.start()
                processes.append(process)
            ready.set()
            answers = [results.get(timeout=30) for process in processes]
            for process in processes:
                process.join(30)
                self.assertEqual(process.exitcode, 0)
            return answers
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                process.join(30)
                process.close()
            results.close()
            results.join_thread()

    def test_binary_names_idempotency_and_persisted_transitions(self):
        project, other = self._project(' á '), self._project()
        payload = {'pid': '1' + '0'*5000, 'é': [0, True, None]}
        original = self.store.submit(project, 'κ ', payload, max_pending=1)
        self.assertEqual(self.store.submit(project, 'κ ', dict(reversed(list(payload.items()))),
                                           max_pending=0), original)
        with self.assertRaises(ConflictError):
            self.store.submit(project, 'κ ', {}, max_pending=0)
        with self.assertRaises(CapacityError):
            self.store.submit(project, 'κ', {}, max_pending=1)
        outside = self.store.submit(other, 'κ ', {}, max_pending=1)
        self.assertIsNone(self.store.get(project.strip(), original['id']))
        self.assertIsNone(self.store.cancel(other, original['id']))
        reopened = MariaDBStore(**self.options)
        self.assertEqual(reopened.get(project, original['id']), original)
        lease = reopened.claim('œuvre', 120, projects=(project, other), preferred_project=other)
        self.assertEqual(lease['id'], outside['id'])
        self.assertEqual(lease['worker'], 'œuvre')
        self.assertTrue(reopened.finish(lease['id'], lease['attempt'], 'failed', {'code': 1}))
        terminal = self.store.cancel(other, lease['id'])
        self.assertEqual((terminal['state'], terminal['result']), ('failed', {'code': 1}))
        self.assertIsNone(terminal['attempt'])
        next_job = reopened.claim('w', 120, projects=(project,), preferred_project=other)
        self.assertEqual(next_job['id'], original['id'])
        self.assertEqual(self.store.cancel(project, original['id'])['state'], 'cancelled')
        self.assertFalse(reopened.finish(next_job['id'], next_job['attempt'], 'succeeded', {}))

    def test_expiry_at_deadline_and_reclaim_fence(self):
        project = self._project()
        job = self.store.submit(project, None, {})
        with patch('pid_service.mariadb._now', return_value=100.0):
            first = self.store.claim('first', 5, projects=(project,))
            self.assertTrue(self.store.heartbeat(job['id'], first['attempt'], 5))
        with patch('pid_service.mariadb._now', return_value=105.0):
            self.assertFalse(self.store.heartbeat(job['id'], first['attempt'], 5))
            self.assertFalse(self.store.finish(job['id'], first['attempt'], 'failed', None))
            second = self.store.claim('second', 5, projects=(project,))
            self.assertNotEqual(first['attempt'], second['attempt'])
            self.assertFalse(self.store.finish(job['id'], first['attempt'], 'succeeded', {}))
            self.assertTrue(self.store.finish(job['id'], second['attempt'], 'succeeded', {}))

    def test_submission_retries_real_innodb_deadlock_and_keeps_one_result(self):
        project, ballast = self._project(), self._project()
        for _ in range(8):
            self.store.submit(ballast, None, {})
        connection = self.store._connection
        with connection() as (_, cursor):
            cursor.execute('SELECT MAX(seq) AS last FROM pid_service_requests')
            last = cursor.fetchone()['last']
        locked, inserting = Event(), Event()
        aborts = []

        def rival():
            with connection() as (db, cursor):
                cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
                cursor.execute('START TRANSACTION')
                try:
                    # Keep this transaction heavier than the one-row submit.
                    cursor.execute('UPDATE pid_service_requests SET updated_at=updated_at+1 '
                                   'WHERE project_digest=?', (_digest(ballast.encode()),))
                    self.assertEqual(cursor.rowcount, 8)
                    # Hold the gap at the end of the primary index until the
                    # submit's INSERT and this transaction's project lock meet.
                    cursor.execute('SELECT seq FROM pid_service_requests FORCE INDEX (PRIMARY) '
                                   'WHERE seq>? FOR UPDATE', (last,))
                    self.assertEqual(cursor.fetchall(), [])
                    locked.set()
                    self.assertTrue(inserting.wait(15))
                    cursor.execute('SELECT digest FROM pid_service_projects WHERE digest=? FOR UPDATE',
                                   (_digest(project.encode()),))
                    # The submit's earlier project INSERT was already undone.
                    self.assertIsNone(cursor.fetchone())
                finally:
                    db.rollback()

        def clock(cursor):
            inserting.set()
            return _now(cursor)

        class ObservedCursor:
            def __init__(self, cursor):
                self.cursor = cursor

            def __getattr__(self, key):
                return getattr(self.cursor, key)

            def execute(self, statement, *params):
                try:
                    return self.cursor.execute(statement, *params)
                except Exception as error:
                    if getattr(error, 'errno', None) == 1213:
                        self.cursor.execute('SELECT @@in_transaction AS active')
                        aborts.append((error.errno, self.cursor.fetchone()['active']))
                        print(f'MariaDB observed deadlock {aborts[-1]} (errno, active transaction)', flush=True)
                    raise

        @contextmanager
        def observed():
            with connection() as (db, cursor):
                yield db, ObservedCursor(cursor)

        payload = {'script': 7}
        with ThreadPoolExecutor(1) as threads:
            competitor = threads.submit(rival)
            self.assertTrue(locked.wait(15))
            with patch.object(self.store, '_connection', observed), patch('pid_service.mariadb._now', clock):
                submitted = self.store.submit(project, 'same key', payload, max_pending=1)
            competitor.result(timeout=15)
        self.assertEqual(aborts, [(1213, 0)])
        self.assertEqual(self.store.submit(project, 'same key', payload, max_pending=0), submitted)

        id = submitted['id']
        first = self.store.claim('first', .5, projects=(project,))
        deadline = monotonic() + 10
        with connection() as (_, cursor):
            while _now(cursor) < first['lease_until']:
                self.assertLess(monotonic(), deadline)
                sleep(.025)
        self.assertFalse(self.store.heartbeat(id, first['attempt'], 10))
        winner = self.store.claim('replacement', 20, projects=(project,))
        self.assertEqual(winner['id'], id)
        self.assertNotEqual(first['attempt'], winner['attempt'])
        result = {'stdout': '7' * INDEX_THRESHOLD, 'stderr': '', 'returncode': 0}
        self.assertFalse(self.store.finish(id, first['attempt'], 'succeeded', result))
        self.assertTrue(self.store.finish(id, winner['attempt'], 'succeeded', result))
        self.assertFalse(self.store.finish(id, winner['attempt'], 'failed', None))
        reopened = MariaDBStore(**self.options)
        self.assertEqual(reopened.get_result(project, id)['result'], result)
        with reopened._connection() as (_, cursor):
            cursor.execute('SELECT COUNT(*) AS jobs, COUNT(requests.result) AS results, '
                           'COUNT(pages.job_id) AS indexes FROM pid_service_requests AS requests '
                           'LEFT JOIN pid_service_result_pages AS pages ON requests.id=pages.job_id '
                           'WHERE requests.project_digest=?', (_digest(project.encode()),))
            self.assertEqual(cursor.fetchone(), {'jobs': 1, 'results': 1, 'indexes': 1})

    def test_paged_blob_reopen_and_lazy_indexing_of_an_old_result(self):
        project, outsider = self._project(), self._project()
        job = self.store.submit(project, None, {'old': True})
        result = {'stdout': '7' * (STRIDE - 1) + '🙂\0' + '8' * INDEX_THRESHOLD,
                  'stderr': 'é\n', 'returncode': 2, 'reason': 'script'}
        lease = self.store.claim('local', 30, projects=(project,))
        self.assertTrue(self.store.finish(job['id'], lease['attempt'], 'failed', result))
        reopened = MariaDBStore(**self.options)
        offsets = dict(stdout_offset=STRIDE - 2, stderr_offset=1, limit=6)
        expected = slice_result(result, STRIDE - 2, 1, 6)
        self.assertEqual(reopened.get_result_page(project, job['id'], **offsets)['result'], expected)
        self.assertIsNone(reopened.get_result_page(outsider, job['id'], **offsets))
        with reopened._transaction() as cursor:
            cursor.execute('DELETE FROM pid_service_result_pages WHERE job_id=?', (job['id'].encode(),))
        self.assertEqual(reopened.get_result_page(project, job['id'], **offsets)['result'], expected)
        self.assertEqual(self.store.get_result(project, job['id'])['result'], result)
        with reopened._connection() as (_, cursor):
            cursor.execute('SELECT job_id FROM pid_service_result_pages WHERE job_id=?', (job['id'].encode(),))
            self.assertEqual(cursor.fetchone()['job_id'], job['id'].encode())

    def test_cancel_reaps_live_child_and_reuses_the_same_slot(self):
        project = self._project()
        first_payload = {'hold': True, 'marker': 'first'}
        second_payload = {'hold': False, 'marker': 'second'}
        with TemporaryDirectory(prefix='mariadb-slot-') as folder:
            directory = Path(folder)
            child = directory / 'child.py'
            child.write_text(
                'import json, os, pathlib, sys, threading\n'
                'for line in sys.stdin:\n'
                '    job = json.loads(line)\n'
                '    marker = pathlib.Path(__file__).with_name(job["marker"])\n'
                '    pending = marker.with_suffix(".pending")\n'
                '    pending.write_text(str(os.getpid()))\n'
                '    pending.replace(marker)\n'
                '    if job["hold"]:\n'
                '        threading.Event().wait()\n'
                '    print(json.dumps({"stdout": "7", "stderr": "", "returncode": 0}), flush=True)\n',
                encoding='utf-8',
            )
            workers = Workers(self.store, 1, 'mariadb-test', WorkerOptions(
                lease_seconds=4, job_timeout=20, ipc_timeout=5, work_dir=directory))
            slot, = workers.slots
            close = slot.close
            reaped, publications = [], []
            committed = Event()

            def observe_close(*args, **kwargs):
                process = slot.process
                close(*args, **kwargs)
                if process is not None:
                    reaped.append((process.pid, process.returncode, monotonic()))

            def publish(project, id, state, result):
                publications.append((project, id, state, result))
                committed.set()

            def start(popen, command, **options):
                return start_worker(popen, [command[0], str(child)], **options)

            def started(marker):
                path = directory / marker
                deadline = monotonic() + 15
                while not path.exists():
                    self.assertLess(monotonic(), deadline, f'child never signalled {marker}')
                    sleep(.02)
                return int(path.read_text()), monotonic()

            workers.on_finished = publish
            with patch('pid_service.runtime.start_worker', start), patch.object(slot, 'close', observe_close):
                workers.start()
                try:
                    first = self.store.submit(project, None, first_payload)
                    workers.wake(first)
                    first_pid, _ = started('first')
                    live = self.store.get(project, first['id'])
                    self.assertEqual((live['state'], live['worker']), ('running', slot.identity))

                    cancel_started = monotonic()
                    cancelled = self.store.cancel(project, first['id'])
                    cancel_committed = monotonic()
                    self.assertEqual((cancelled['state'], cancelled['result']), ('cancelled', None))
                    second = self.store.submit(project, None, second_payload)
                    workers.wake(second)
                    second_pid, reused = started('second')
                    self.assertTrue(committed.wait(15))
                    self.assertFalse(self.store.finish(first['id'], live['attempt'], 'succeeded', {}))
                    self.assertNotEqual(first_pid, second_pid)
                    (reaped_pid, status, stop), = reaped
                    self.assertEqual(reaped_pid, first_pid)
                    self.assertIsNotNone(status)
                    self.assertNotEqual(status, 0)
                    self.assertLessEqual(stop, reused)
                    self.assertLess(reused - cancel_committed, 15)
                finally:
                    workers.close(grace=5)

        result = {'stdout': '7', 'stderr': '', 'returncode': 0}
        self.assertEqual(publications, [(project, second['id'], 'succeeded', result)])
        reopened = MariaDBStore(**self.options)
        self.assertEqual(reopened.get_result(project, first['id'])['state'], 'cancelled')
        self.assertEqual(reopened.get_result(project, second['id'])['result'], result)
        print(f'MariaDB cancellation: reaped in {stop - cancel_started:.3f}s, '
              f'reused after commit in {reused - cancel_committed:.3f}s', flush=True)

    def test_configured_connector_bounds_greeting_and_blocked_sql(self):
        import mariadb

        with closing(socket.socket()) as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            start = monotonic()
            with self.assertRaises(mariadb.Error):
                mariadb.connect(host='127.0.0.1', port=listener.getsockname()[1],
                                user='unused', connect_timeout=1, read_timeout=10, write_timeout=5)
            connect_elapsed = monotonic() - start
        self.assertGreaterEqual(connect_elapsed, .8)
        self.assertLess(connect_elapsed, 8)

        project = self._project()
        job = self.store.submit(project, None, {})
        running = self.store.claim('blocked', 30, projects=(project,))
        bounded = MariaDBStore(**dict(self.options, read_timeout=1,
                                      init_command='SET SESSION innodb_lock_wait_timeout=20'))
        with self.store._transaction() as cursor:
            self.assertEqual(self.store._lease(cursor, job['id'].encode())['state'], 'running')
            start = monotonic()
            with self.assertRaises(mariadb.Error) as caught:
                bounded.heartbeat(job['id'], running['attempt'], 30)
            read_elapsed = monotonic() - start
            self.assertEqual(caught.exception.errno, 2013)
        self.assertGreaterEqual(read_elapsed, .8)
        self.assertLess(read_elapsed, 8)
        self.assertTrue(self.store.finish(job['id'], running['attempt'], 'succeeded', {}))
        print(f'MariaDB connector: greeting expired in {connect_elapsed:.3f}s, '
              f'blocked SQL read expired in {read_elapsed:.3f}s', flush=True)

    def test_overlapping_batches_can_claim_in_opposite_assignment_order(self):
        project = self._project()
        ids = [self.store.submit(project, None, {})['id'] for _ in range(8)]
        cancelled = self.store.submit(project, None, {})['id']
        self.store.cancel(project, cancelled)
        ready = Barrier(2)
        forward = [(f'forward-{i}', id) for i, id in enumerate([*ids, cancelled])]
        reverse = [(f'reverse-{i}', id) for i, id in enumerate([cancelled, *reversed(ids)])]
        with self.assertRaisesRegex(ValueError, 'worker'):
            self.store.claim_many([forward[0], ('', ids[1])], 120)
        self.assertEqual(self.store.get_status(project, ids[0])['state'], 'queued')

        def claim_batch(assignments):
            ready.wait(timeout=15)
            return self.store.claim_many(assignments, 120)

        with ThreadPoolExecutor(2) as pool:
            batches = list(pool.map(claim_batch, (forward, reverse)))

        claimed = []
        for assignments, jobs in zip((forward, reverse), batches, strict=True):
            for (worker, job_id), job in zip(assignments, jobs, strict=True):
                if job is not None:
                    self.assertEqual((job['id'], job['worker']), (job_id, worker))
                    claimed.append(job_id)
        self.assertCountEqual(claimed, ids)

    def test_contended_legacy_index_preserves_page_then_backfills(self):
        project = self._project()
        self.store.submit(project, None, {})
        job = self.store.claim('indexer', 30, projects=(project,))
        id = job['id']
        result = {'stdout': '8' * INDEX_THRESHOLD, 'stderr': 'é', 'returncode': 0}
        self.assertTrue(self.store.finish(id, job['attempt'], 'succeeded', result))
        with self.store._transaction() as cursor:
            cursor.execute('DELETE FROM pid_service_result_pages WHERE job_id=?', (id.encode(),))

        def get_page():
            return self.store.get_result_page(project, id, stdout_offset=0, stderr_offset=0, limit=4)

        def indexed():
            with self.store._connection() as (_, cursor):
                cursor.execute('SELECT job_id FROM pid_service_result_pages WHERE job_id=?', (id.encode(),))
                return cursor.fetchone()

        expected = dict(self.store.get_status(project, id),
                        result=slice_result(result, 0, 0, 4))
        # A foreign-key check for the optional index must take a lock on this row.
        with self.store._transaction() as cursor:
            self.assertEqual(self.store._lease(cursor, id.encode())['state'], 'succeeded')
            self.assertEqual(get_page(), expected)
            self.assertIsNone(indexed())
        self.assertEqual(get_page(), expected)
        self.assertEqual(indexed()['job_id'], id.encode())

    def test_submissions_and_claims_from_separate_processes(self):
        project = self._project()
        submitted = self._parallel(_submit_concurrently, project, 5)
        common = {same_id for same_id, _ in submitted}
        own = {own_id for _, own_id in submitted if own_id is not None}
        self.assertEqual((len(common), len(own)), (1, 2))
        ids = common | own
        claimed = [id for worker in self._parallel(_claim_concurrently, project, 5) for id in worker]
        self.assertEqual(len(claimed), 3)
        self.assertEqual(set(claimed), ids)
        for id in ids:
            self.assertEqual(self.store.get(project, id)['result'], {'ok': True})


if __name__ == '__main__':
    unittest.main()
