"""SQLite result ranges, including historical queues and fenced commits."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from pid_service.backup import backup_queue
from pid_service.result_pages import STRIDE, encode_indexed_result, index_existing_result
from pid_service.store import _SCHEMA, SQLiteStore
from test_pid_service_acceptance import local_temp


LARGE = {
    'stdout': '9' * 4095 + '🙂\n\0é' + '0123456789\n' * 7000,
    'stderr': 'E\0🙂\n' + 'é' * 8192,
    'returncode': 2,
    'reason': 'oom',
}


def encoded(result):
    return json.dumps(result, allow_nan=False, separators=(',', ':'), sort_keys=True)


class SQLiteResultIndexTests(unittest.TestCase):
    def setUp(self):
        scratch = local_temp('result-index-')
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / 'queue.sqlite'

    def queue(self, *, legacy=None, encoding='UTF-8'):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(f"PRAGMA encoding='{encoding}'")
            db.execute(_SCHEMA)
            if legacy is not None:
                db.execute("INSERT INTO pid_service_requests "
                           "(id, project, state, payload, result, created_at, updated_at) "
                           "VALUES ('old', 'p', 'failed', '{}', ?, 1, 2)", (legacy,))
        return SQLiteStore(self.path)

    def finish(self, store, result=LARGE):
        store.submit('p', None, {})
        job = store.claim('test', 30)
        state = 'failed' if result['returncode'] else 'succeeded'
        self.assertTrue(store.finish(job['id'], job['attempt'], state, result))
        return job['id']

    def page(self, store, job_id, *, project='p'):
        return store.get_result_page(project, job_id, stdout_offset=4094, stderr_offset=1, limit=6)

    def assert_page(self, job):
        self.assertEqual(job['state'], 'failed')
        self.assertEqual(job['result'], {
            'stdout': LARGE['stdout'][4094:4100],
            'stderr': LARGE['stderr'][1:7],
            'stdout_next_offset': 4100,
            'stderr_next_offset': 7,
            'returncode': 2,
            'reason': 'oom',
        })

    def raw(self, job_id):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute('SELECT result, length(page_index) '
                              'FROM pid_service_requests LEFT JOIN pid_service_result_index '
                              'ON job_id=id WHERE id=?', (job_id,)).fetchone()

    def test_indexed_completion_reopens_from_backup_with_exact_legacy_json(self):
        store = self.queue()
        with store.writer():
            job_id = self.finish(store)
        raw, index_size = self.raw(job_id)
        self.assertEqual(raw, encoded(LARGE))
        self.assertGreater(index_size, 0)
        self.assertLess(index_size, 2048)
        output = backup_queue(self.path, self.path.with_name('copy.sqlite'))
        reopened = SQLiteStore(output)
        self.assertEqual(reopened.get_result('p', job_id)['result'], LARGE)
        page = self.page(reopened, job_id)
        self.assert_page(page)
        self.assertEqual({key: value for key, value in page.items() if key != 'result'},
                         reopened.get_status('p', job_id))
        compact = reopened.get_result_page('p', job_id, stdout_offset=0, stderr_offset=0, limit=128,
                                           include_terminal_status=False)
        self.assertEqual(set(compact), {'id', 'project', 'state', 'result'})
        self.assertIsNone(self.page(reopened, job_id, project='outside'))

    def test_existing_canonical_row_backfills_without_waiting_for_locked_writer(self):
        raw = encoded(LARGE)
        store = self.queue(legacy=raw)
        with closing(sqlite3.connect(self.path, isolation_level=None)) as peer:
            peer.execute('BEGIN IMMEDIATE')
            self.assert_page(self.page(store, 'old'))
            self.assertEqual(self.raw('old'), (raw, None))
            peer.rollback()
        self.assert_page(self.page(store, 'old'))
        persisted, index_size = self.raw('old')
        self.assertEqual(persisted, raw)
        self.assertGreater(index_size, 0)
        with patch.object(store, '_read_indexed_page', wraps=store._read_indexed_page) as indexed:
            self.assert_page(self.page(store, 'old'))
            indexed.assert_called_once()

    def test_full_http_result_skips_unused_terminal_status(self):
        store = self.queue()
        ticket = store.submit('p', None, {})
        job_id = ticket['id']
        self.assertEqual(store.get_result_for_http('p', job_id), store.get_result('p', job_id))
        lease = store.claim('test', 30)
        self.assertEqual(store.get_result_for_http('p', job_id), store.get_result('p', job_id))
        self.assertTrue(store.finish(job_id, lease['attempt'], 'failed', LARGE))
        self.assertEqual(store.get_result_for_http('p', job_id),
                         dict(id=job_id, project='p', state='failed', result=LARGE))
        self.assertEqual(store.get_result('p', job_id)['created_at'], ticket['created_at'])
        self.assertIsNone(store.get_result_for_http('other', job_id))

    def test_noncanonical_legacy_row_remains_readable(self):
        raw = json.dumps(LARGE, indent=1, ensure_ascii=False)
        store = self.queue(legacy=raw)
        self.assert_page(self.page(store, 'old'))
        self.assertEqual(self.raw('old'), (raw, None))

    def test_existing_ascii_offsets_require_exact_canonical_json(self):
        result = {
            'stdout': '2' * (STRIDE - 1) + '\nline/ ' * (STRIDE * 4),
            'stderr': 'E\n',
            'returncode': 2,
            'custom': {'nested': ['yes', None], 'text': '" quoted "'},
        }
        raw, want = encode_indexed_result(result)
        encodings = [
            (raw, want),
            (raw.replace('line/', 'line\\/', 1), None),
            (raw.replace('\\n', '\\u000a', 1), None),
            (raw.replace('stderr":"E\\n"', 'stderr":"\\u0045\\n"', 1), None),
            (raw.replace('"returncode":2', '"returncode": 2', 1), None),
            (raw[:-1] + ',"stderr":"E\\n"}', None),
            (raw + ' ', None),
        ]
        for encoded, expected in encodings:
            for stored in (encoded, encoded.encode('ascii')):
                with self.subTest(kind=type(stored), canonical=bool(expected)):
                    self.assertEqual(json.loads(stored), result)
                    self.assertEqual(index_existing_result(stored, result), expected)

    def test_canonical_ascii_row_backfills_without_serializing_the_streams(self):
        result = {'stdout': '9' * (STRIDE - 1) + '\nabc\n' * (STRIDE * 4),
                  'stderr': 'other\n', 'returncode': 2}
        raw = encoded(result)
        store = self.queue(legacy=raw)
        with patch('pid_service.result_pages.encode_indexed_result', side_effect=AssertionError('unneeded')):
            self.assertEqual(self.page(store, 'old')['result']['stdout'], result['stdout'][4094:4100])
        persisted, size = self.raw('old')
        self.assertEqual(persisted, raw)
        self.assertGreater(size, 0)
        self.assertEqual(self.page(store, 'old')['result']['stdout'], result['stdout'][4094:4100])

    def test_short_result_has_no_index_and_pending_or_cancelled_has_no_page(self):
        store = self.queue()
        short = {'stdout': '1 2\n', 'stderr': '', 'returncode': 0}
        job_id = self.finish(store, short)
        self.assertEqual(self.raw(job_id), (encoded(short), None))
        page = store.get_result_page('p', job_id, stdout_offset=0, stderr_offset=None, limit=2)
        self.assertEqual(page['result'], {
            'stdout': '1 ', 'stderr': '', 'returncode': 0,
            'stdout_next_offset': 2, 'stderr_next_offset': None,
        })
        self.assertEqual({key: value for key, value in page.items() if key != 'result'},
                         store.get_status('p', job_id))
        queued = store.submit('p', None, {})['id']
        for state in ('queued', 'running', 'cancelled'):
            with self.subTest(state=state):
                if state == 'running':
                    self.assertEqual(store.claim('test', 30)['id'], queued)
                elif state == 'cancelled':
                    store.cancel('p', queued)
                page = self.page(store, queued)
                self.assertEqual(page['state'], state)
                self.assertEqual(page, dict(store.get_status('p', queued), result=None))

    def test_rejected_lease_or_index_insert_does_not_publish_result(self):
        store = self.queue()
        store.submit('p', None, {})
        job = store.claim('test', 30)
        self.assertFalse(store.finish(job['id'], 'stale', 'failed', LARGE))
        self.assertEqual(self.raw(job['id']), (None, None))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TRIGGER reject_index BEFORE INSERT ON pid_service_result_index "
                       "BEGIN SELECT RAISE(ABORT, 'reject range index'); END")
        with store.writer():
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'reject range index'):
                store.finish(job['id'], job['attempt'], 'failed', LARGE)
        self.assertEqual(self.raw(job['id']), (None, None))
        self.assertEqual(self.page(store, job['id'])['state'], 'running')

    def test_range_reads_work_with_utf16_and_without_blobopen(self):
        connect = sqlite3.connect

        class NoBlobOpen(sqlite3.Connection):
            blobopen = None

        queries = []

        def without_blobopen(*args, **options):
            db = connect(*args, factory=NoBlobOpen, **options)
            db.set_trace_callback(queries.append)
            return db

        for encoding in ('UTF-8', 'UTF-16le', 'UTF-16be'):
            with self.subTest(encoding=encoding):
                self.path = self.path.with_name(f'{encoding}.sqlite')
                store = self.queue(encoding=encoding)
                self.assertEqual(store._encoding, encoding)
                job_id = self.finish(store)
                self.assert_page(self.page(store, job_id))
                with patch('pid_service.store.sqlite3.connect', new=without_blobopen):
                    queries.clear()
                    self.assert_page(self.page(store, job_id))
                    ranges = [query for query in queries if 'substr(CAST(result AS BLOB)' in query]
                    self.assertEqual(len(ranges), 1)
                    self.assertEqual(ranges[0].count('substr(CAST(result AS BLOB)'), 2)
                    for stdout_offset, stderr_offset in ((None, 0), (4094, None), (None, None)):
                        queries.clear()
                        page = store.get_result_page('p', job_id, stdout_offset=stdout_offset,
                                                     stderr_offset=stderr_offset, limit=6)
                        from pid_service.result_pages import slice_result

                        self.assertEqual(page['result'], slice_result(LARGE, stdout_offset, stderr_offset, 6))
                        spans = sum(offset is not None for offset in (stdout_offset, stderr_offset))
                        ranges = [query for query in queries if 'substr(CAST(result AS BLOB)' in query]
                        self.assertEqual(len(ranges), bool(spans))
                        if ranges:
                            self.assertEqual(ranges[0].count('substr(CAST(result AS BLOB)'), spans)
