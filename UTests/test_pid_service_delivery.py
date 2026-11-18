"""Exercise the result path across confirmed, rejected and external writes."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Barrier, Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from pid_service.client import Client, ClientError
from pid_service.protocol import status
from pid_service.runtime import WorkerOptions, Workers
from pid_service.server import Gateway, ResultWaits
from pid_service.store import SQLiteStore
from test_pid_service_acceptance import local_temp


class ResultDelivery(unittest.TestCase):
    def setUp(self):
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        self.folder = contexts.enter_context(local_temp('result-delivery-'))
        self.path = Path(self.folder) / 'queue #.sqlite'
        self.now = 42
        self.store = SQLiteStore(self.path, clock=lambda: self.now)
        contexts.enter_context(self.store.writer())
        self.gateway = contexts.enter_context(Gateway(('127.0.0.1', 0), self.store,
                                                      {'a': 'token-a', 'b': 'token-b'}))
        server = Thread(target=self.gateway.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        server.start()
        self.addCleanup(server.join)
        self.addCleanup(self.gateway.shutdown)
        url = f'http://127.0.0.1:{self.gateway.server_port}'
        self.client = Client(url, 'token-a')
        self.other = Client(url, 'token-b')
        self.result = {'stdout': '0 7\n', 'stderr': '', 'returncode': 0}

    def claim(self):
        self.store.submit('a', None, {'marker': [1, 2]})
        return self.store.claim('local', 10)

    def test_public_projection_matches_status_and_observes_external_results(self):
        job = self.claim()
        key = job['id']
        self.assertEqual(self.store.get_status('a', key), status(job))
        self.assertIsNone(self.store.get_result('a', key)['result'])
        self.assertIsNone(self.store.get_status('b', key))
        other = SQLiteStore(self.path, clock=lambda: self.now)
        self.assertTrue(other.finish(key, job['attempt'], 'succeeded', self.result))
        self.assertEqual(self.store.get_result('a', key)['result'], self.result)
        self.assertEqual(self.client.job(key), status(other.get('a', key)))

    def test_opted_in_compact_result_keeps_wire_contract(self):
        job = self.claim()
        key = job['id']
        running = self.client.result(key)
        self.gateway.read_result = self.store.get_result_for_http
        self.assertEqual(self.client.result(key), running)
        self.assertTrue(self.store.finish(key, job['attempt'], 'succeeded', self.result))
        compact = self.client.result(key)
        with self.assertRaises(ClientError) as error:
            self.other.result(key)
        self.assertEqual(error.exception.status, 404)
        self.gateway.read_result = None
        self.assertEqual(compact, self.client.result(key))
        self.assertEqual(compact, dict(self.result, state='succeeded', id=key))

    def test_committed_finish_wakes_waiter_without_reading_again(self):
        job = self.claim()
        nodes = Workers(self.store, 1, 'test', WorkerOptions())
        nodes.on_finished = self.gateway.results.publish
        slot = SimpleNamespace(identity='local', execute=lambda *_: self.result, remember=lambda _: None)
        entered = Event()
        read_result = self.store.get_result

        def read_once(*args, **kwargs):
            result = read_result(*args, **kwargs)
            entered.set()
            return result

        with (ThreadPoolExecutor(1) as pool,
              patch.object(self.store, 'get_result', side_effect=read_once) as reader):
            pending = pool.submit(self.client.result, job['id'], wait_ms=1000)
            self.assertTrue(entered.wait(3))
            nodes._evaluate(slot, job, None, lambda: True)
            self.assertEqual(pending.result(timeout=3), {**self.result, 'id': job['id'], 'state': 'succeeded'})
            self.assertEqual(reader.call_count, 1)
            self.assertEqual(self.client.result(job['id'])['stdout'], '0 7\n')
            self.assertEqual(reader.call_count, 2)
            with self.assertRaises(ClientError) as missing:
                self.other.result(job['id'])
            self.assertEqual(missing.exception.status, 404)

    def test_expired_attempt_does_not_publish_and_cancel_keeps_confirmed_state(self):
        job = self.claim()
        nodes = Workers(self.store, 1, 'test', WorkerOptions())
        nodes.on_finished = self.gateway.results.publish
        slot = SimpleNamespace(identity='local', execute=lambda *_: self.result, remember=lambda _: None)
        key = job['id']
        self.now += 10
        nodes._evaluate(slot, job, None, lambda: False)
        self.assertEqual(self.client.result(key)['state'], 'running')
        reclaimed = self.store.claim('replacement', 10)
        self.assertTrue(self.store.finish(key, reclaimed['attempt'], 'succeeded', self.result))
        self.assertEqual(self.client.cancel(key)['state'], 'succeeded')
        self.assertEqual(self.client.result(key)['stdout'], '0 7\n')

    def test_direct_delivery_serves_two_different_pages_and_the_complete_result(self):
        job = self.claim()
        key = job['id']
        result = {'stdout': '12345678901234567890\n', 'stderr': 'é\0🙂\n', 'returncode': 2, 'reason': 'script'}
        ready = Barrier(4)

        def wait_after_read(reader):
            def read(*args, **kwargs):
                answer = reader(*args, **kwargs)
                ready.wait(timeout=3)
                return answer
            return read

        read_full = wait_after_read(self.store.get_result)
        read_page = wait_after_read(self.store.get_result_page)
        with (ThreadPoolExecutor(3) as pool,
              patch.object(self.store, 'get_result', side_effect=read_full) as full_reader,
              patch.object(self.store, 'get_result_page', side_effect=read_page) as page_reader):
            first = pool.submit(self.client.result_page, key, wait_ms=1000, stdout_offset=2, limit=3)
            second = pool.submit(self.client.result_page, key, wait_ms=1000, stdout_offset=None,
                                 stderr_offset=2, limit=3)
            full = pool.submit(self.client.result, key, wait_ms=1000)
            ready.wait(timeout=3)
            self.assertTrue(self.store.finish(key, job['attempt'], 'failed', result))
            self.gateway.results.publish('a', key, 'failed', result)
            self.assertEqual(first.result(timeout=3), {
                **result, 'id': key, 'state': 'failed', 'stdout': '345', 'stderr': 'é\0🙂',
                'stdout_next_offset': 5, 'stderr_next_offset': 3,
            })
            self.assertEqual(second.result(timeout=3), {
                **result, 'id': key, 'state': 'failed', 'stdout': '', 'stderr': '🙂\n',
                'stdout_next_offset': None, 'stderr_next_offset': None,
            })
            self.assertEqual(full.result(timeout=3), {**result, 'id': key, 'state': 'failed'})
            self.assertEqual((full_reader.call_count, page_reader.call_count), (1, 2))

    def test_result_page_validates_query_and_project(self):
        job = self.claim()
        route = f"/v1/jobs/{job['id']}/result-page"
        for query in ('limit=0', 'limit=8193', 'limit=1&limit=2', 'stdout_offset=-1',
                      'stderr_offset=', 'wait_ms=1001', 'unknown=1'):
            with self.subTest(query=query):
                with self.assertRaises(ClientError) as invalid:
                    self.client.request(f'{route}?{query}')
                self.assertEqual(invalid.exception.status, 400)
        with self.assertRaises(ClientError) as missing:
            self.other.result_page(job['id'])
        self.assertEqual(missing.exception.status, 404)
        self.assertEqual(self.client.result_page(job['id'])['state'], 'running')
        self.assertTrue(self.store.finish(job['id'], job['attempt'], 'succeeded', self.result))
        end = self.client.result_page(job['id'], stdout_offset=10**60, stderr_offset=None)
        self.assertEqual((end['stdout'], end['stdout_next_offset']), ('', None))

    def test_failed_commit_never_publishes_a_result(self):
        job = self.claim()
        peer = SQLiteStore(self.path, timeout=.05, clock=lambda: self.now)
        nodes = Workers(peer, 1, 'test', WorkerOptions())
        nodes.on_finished = self.gateway.results.publish
        slot = SimpleNamespace(identity='local', execute=lambda *_: self.result, remember=lambda _: None)
        with peer.writer(), closing(sqlite3.connect(self.path, isolation_level=None)) as reader:
            reader.execute('BEGIN')
            reader.execute('SELECT state FROM pid_service_requests').fetchall()
            with self.assertRaises(sqlite3.OperationalError):
                nodes._evaluate(slot, job, None, lambda: True)
            reader.rollback()
            self.assertEqual(self.client.result(job['id'])['state'], 'running')
            nodes._evaluate(slot, job, None, lambda: True)
        self.assertEqual(self.client.result(job['id'])['stdout'], '0 7\n')

    def test_external_completion_uses_sqlite_after_the_wait(self):
        job = self.claim()
        other = SQLiteStore(self.path, clock=lambda: self.now)
        entered = Event()
        read = self.store.get_result

        def observe(*args, **kwargs):
            result = read(*args, **kwargs)
            entered.set()
            return result

        with (ThreadPoolExecutor(1) as pool,
              patch.object(self.store, 'get_result', side_effect=observe) as reader):
            pending = pool.submit(self.client.result, job['id'], wait_ms=500)
            self.assertTrue(entered.wait(3))
            self.assertTrue(other.finish(job['id'], job['attempt'], 'succeeded', self.result))
            self.assertEqual(pending.result(timeout=3)['stdout'], '0 7\n')
            self.assertEqual(reader.call_count, 2)

    def test_projected_read_recovers_an_interrupted_peer_write(self):
        payload = {'data': 'a' * 400000}
        job = self.store.submit('a', None, payload)
        # Spill dirty pages before simulating a process exit without rollback.
        peer = """import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute('PRAGMA cache_size=5')
db.execute('BEGIN IMMEDIATE')
db.execute('UPDATE pid_service_requests SET payload=replace(payload, ?, ?)', ('a', 'b'))
os._exit(0)
"""
        subprocess.run([sys.executable, '-B', '-c', peer, str(self.path)], check=True)
        journal = self.path.with_name(self.path.name + '-journal')
        with journal.open('rb') as header:
            self.assertNotEqual(header.read(8), bytes(8))
        self.assertEqual(self.client.job(job['id']), status(job))
        self.assertFalse(journal.exists())
        self.assertEqual(self.store.get('a', job['id'])['payload'], payload)

    def test_recent_local_admission_removes_the_first_read(self):
        self.gateway.result_grace = .5
        ticket = self.client.submit({'entry': 'x.xd', 'files': {'x.xd': ''}, 'optimize': False})
        job = self.store.claim('local', 10)
        self.assertEqual(ticket['id'], job['id'])
        subscribe = self.gateway.results.subscribe
        entered = Event()

        @contextmanager
        def listen(*args, **kwargs):
            with subscribe(*args, **kwargs) as subscription:
                entered.set()
                yield subscription

        with (ThreadPoolExecutor(1) as pool, patch.object(self.gateway.results, 'subscribe', listen),
              patch.object(self.store, 'get_result', side_effect=AssertionError('unexpected read'))):
            reply = pool.submit(self.client.result, job['id'], wait_ms=1000)
            self.assertTrue(entered.wait(2))
            self.assertTrue(self.store.finish(job['id'], job['attempt'], 'succeeded', self.result))
            self.gateway.results.publish('a', job['id'], 'succeeded', self.result)
            self.assertEqual(reply.result(timeout=3)['stdout'], '0 7\n')

    def test_large_result_is_not_retained_after_delivery(self):
        waits = ResultWaits(1, track_local=True)
        with waits.subscribe('a', 'x', 500) as (waiter, local):
            self.assertFalse(local)
            waits.publish('a', 'x', 'succeeded', {**self.result, 'stdout': 'x' * 70000})
            self.assertTrue(waiter.wait(0))
            self.assertEqual(len(waiter.body['stdout']), 70000)
        waits.admitted('a', 'x')  # A delayed submit acknowledgement after publish.
        with waits.subscribe('a', 'x', 500) as (waiter, local):
            self.assertFalse(local)
            self.assertIsNone(waiter.body)
