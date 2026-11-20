"""Short end-to-end checks with the official MCP client over stdio."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import asyncio
import sys
from threading import Thread
import unittest
from unittest.mock import patch

from d0 import Pool
from native_test_paths import native_timeout
from pid_service.protocol import is_terminal
from pid_service.server import Gateway, Handler
from pid_service.store import SQLiteStore
from test_pid_service_acceptance import ORDERED, ROOT, compiler_reference, native_engine
from test_pid_service_https import _TOKENS, _move, https_service, https_temp

try:
    from mcp import Client, StdioServerParameters
    from mcp.server import MCPServer
except ImportError:
    MCPServer = None


@unittest.skipIf(MCPServer is None, 'requires the optional MCP SDK')
class StdioAcceptance(unittest.TestCase):
    def connect(self, url, folder, project='alpha', *, mode='auto'):
        params = StdioServerParameters(
            command=sys.executable, args=['-B', '-m', 'pid_service', 'mcp', '--url', url],
            cwd=ROOT, env={'PID_SERVICE_TOKEN': _TOKENS[project], 'SSL_CERT_FILE': str(folder / 'cert.pem')},
        )
        return Client(params, mode=mode, read_timeout_seconds=native_timeout(8))

    async def tool(self, client, name, **arguments):
        reply = await client.call_tool(name, arguments)
        self.assertFalse(reply.is_error, reply.content)
        self.assertIsInstance(reply.structured_content, dict)
        return reply.structured_content

    async def result(self, client, job_id, **options):
        for _ in range(8):
            result = await self.tool(client, 'pid_result', job_id=job_id, **options)
            if is_terminal(result['state']):
                return result
        self.fail(f'job {job_id} did not finish during the test')

    def test_two_clients_share_durable_jobs_and_match_cli(self):
        gmp = native_engine()
        if gmp is None:
            self.skipTest('requires the native GMP driver')
        first, second = ORDERED, _move(9, 4)
        expected = [compiler_reference(case, gmp) for case in (first, second)]
        self.assertTrue(all(result[2] == 0 for result in expected), expected)

        async def exercise(url, folder):
            async with self.connect(url, folder) as one, self.connect(url, folder, mode='legacy') as two:
                self.assertEqual({tool.name for tool in (await one.list_tools()).tools},
                                 {'pid_submit', 'pid_status', 'pid_result', 'pid_cancel'})
                left, right = await asyncio.gather(
                    self.tool(one, 'pid_submit', **first.request(), key='wide'),
                    self.tool(two, 'pid_submit', **second.request(), key='move'),
                )
                self.assertNotEqual(left['id'], right['id'])
                pages = await asyncio.gather(self.result(two, left['id'], limit=257), self.result(one, right['id']))
                for client, actual, reference in zip((two, one), pages, expected):
                    stdout, stderr, code = actual['stdout'], actual['stderr'], actual['returncode']
                    while actual['stdout_next_offset'] is not None or actual['stderr_next_offset'] is not None:
                        actual = await self.result(client, actual['id'], limit=257,
                                                   stdout_offset=actual['stdout_next_offset'],
                                                   stderr_offset=actual['stderr_next_offset'])
                        stdout += actual['stdout']
                        stderr += actual['stderr']
                    self.assertEqual((stdout, stderr, code), reference)
                status = await self.tool(two, 'pid_status', job_id=left['id'])
                self.assertEqual(status['state'], 'succeeded')
                conflict = await two.call_tool('pid_submit', dict(second.request(), key='wide'))
                self.assertTrue(conflict.is_error)
            async with self.connect(url, folder) as reopened, self.connect(url, folder, 'beta') as outsider:
                retry = await self.tool(reopened, 'pid_submit', **first.request(), key='wide')
                self.assertEqual(retry['id'], left['id'])
                self.assertEqual((await self.result(reopened, left['id']))['stdout'], expected[0][0])
                hidden = await outsider.call_tool('pid_status', {'job_id': left['id']})
                self.assertTrue(hidden.is_error)

        with https_temp('service-mcp-two-') as folder:
            with https_service(folder, gmp, slots=2) as url:
                asyncio.run(exercise(url, folder))

    def test_cancellation_and_unicode_result_pages(self):
        lookup = Handler._lookup_result

        def only_pages(*args, **kwargs):
            if not kwargs.get('paged'):
                raise AssertionError('MCP requested the legacy full-result route')
            return lookup(*args, **kwargs)

        async def exercise(url, folder, store):
            async with self.connect(url, folder) as client:
                bundle = _move(3, 4).request()
                queued = await self.tool(client, 'pid_submit', **bundle, key='.')
                bad_id = await client.call_tool('pid_status', {'job_id': '.'})
                self.assertTrue(bad_id.is_error)
                self.assertIn('Invalid job ID', bad_id.content[0].text)
                pending = await self.tool(client, 'pid_result', job_id=queued['id'], wait_ms=0)
                self.assertEqual(pending['state'], 'queued')
                self.assertNotIn('stdout', pending)
                cancelled = await self.tool(client, 'pid_cancel', job_id=queued['id'])
                self.assertEqual(cancelled['state'], 'cancelled')
                result = await self.result(client, queued['id'])
                self.assertEqual((result['returncode'], result['reason']), (130, 'cancelled'))

                ticket = await self.tool(client, 'pid_submit', **bundle)
                lease = store.claim('fixture', 15)
                self.assertEqual(lease['id'], ticket['id'])
                stdout, stderr = '340282366920938463463374607431768211456\n', 'é🙂\n'
                self.assertTrue(store.finish(ticket['id'], lease['attempt'], 'succeeded', {
                    'stdout': stdout, 'stderr': stderr, 'returncode': 0,
                }))
                page = await self.result(client, ticket['id'], limit=2)
                self.assertEqual((page['stdout'], page['stderr']), (stdout[:2], stderr[:2]))
                middle = await self.result(client, ticket['id'], limit=2,
                                           stdout_offset=page['stdout_next_offset'],
                                           stderr_offset=page['stderr_next_offset'])
                self.assertIsNone(middle['stderr_next_offset'])
                tail = await self.result(client, ticket['id'], stdout_offset=middle['stdout_next_offset'],
                                         stderr_offset=middle['stderr_next_offset'])
                self.assertEqual(tuple(page[stream] + middle[stream] + tail[stream]
                                       for stream in ('stdout', 'stderr')), (stdout, stderr))
                self.assertEqual((tail['stdout_next_offset'], tail['stderr_next_offset']), (None, None))
                invalid = await client.call_tool('pid_result', {'job_id': ticket['id'], 'limit': 0})
                self.assertTrue(invalid.is_error)

        with https_temp('service-mcp-results-') as folder:
            store = SQLiteStore(folder / 'jobs.sqlite')
            with (Gateway(('127.0.0.1', 0), store, _TOKENS, result_grace=0) as server,
                  patch.object(Handler, '_lookup_result', only_pages)):
                thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .05})
                thread.start()
                try:
                    asyncio.run(exercise(f'http://127.0.0.1:{server.server_port}', folder, store))
                finally:
                    server.shutdown()
                    thread.join()

    def test_submit_keeps_retry_hint_when_gateway_response_is_missing(self):
        async def exercise(url, folder):
            async with self.connect(url, folder) as client:
                reply = await client.call_tool('pid_submit', dict(_move(3, 4).request(), key='fixture'))
                self.assertTrue(reply.is_error)
                detail = reply.content[0].text
                self.assertIn("Could not read a PID service response.", detail)
                self.assertIn("Retry with the same bundle and idempotency key", detail)

        with https_temp('service-mcp-response-') as folder:
            store = SQLiteStore(folder / 'jobs.sqlite')
            with (Gateway(('127.0.0.1', 0), store, _TOKENS) as server,
                  patch.object(Handler, '_json', return_value=None)):
                thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .05})
                thread.start()
                try:
                    asyncio.run(exercise(f'http://127.0.0.1:{server.server_port}', folder))
                finally:
                    server.shutdown()
                    thread.join()

    def test_gmp_oom_recovers_and_keeps_checkpoint(self):
        gmp = native_engine()
        if gmp is None:
            self.skipTest('requires the native GMP driver')

        async def exercise(url, folder):
            async with self.connect(url, folder) as client:
                async def move(x, y):
                    ticket = await self.tool(client, 'pid_submit', **_move(x, y).request())
                    return await self.result(client, ticket['id'])

                self.assertEqual((await move(3, 4))['stdout'], '0 7\n')
                failed = await move(5, 2)
                self.assertEqual((failed['state'], failed['returncode'], failed['reason']),
                                 ('failed', 2, 'oom'))
                self.assertIn('ran out of memory', failed['stderr'])
                self.assertEqual((await move(9, 4))['stdout'], '0 13\n')

        with https_temp('service-mcp-oom-') as folder:
            with https_service(folder, gmp, fault=True) as url:
                asyncio.run(exercise(url, folder))
            cache, = (folder / 'cache').glob('*.sqlite')
            stop = Pool().load(cache, programs=[7]).analyze(7).evaluate((3, 4), 1 << 96, stop_variable=0)
            self.assertEqual((stop.values, stop.first_zero, stop.terminated), ((0, 7), 1, True))
