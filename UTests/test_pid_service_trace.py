"""Check timing correlation along the HTTPS, SQLite and worker boundaries."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import io
import json
import os
from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from native_test_paths import native_timeout
from pid_service import execution
from pid_service.client import Client
from pid_service.trace import ENV, Trace
from test_pid_service_acceptance import local_temp
from test_pid_service_https import _TOKENS, _move, https_service


class ServiceTraceTests(unittest.TestCase):
    def test_worker_trace_accepts_gateway_ids_and_ignores_invalid_metadata(self):
        ids = ("sweep-test", "z" * 128, "bad\nid")
        payload = {"entry": "main.xd", "files": {"main.xd": "7\n"}, "optimize": False}
        rows = b"".join(execution.encode({**payload, "trace_job": job_id}) + b"\n" for job_id in ids)
        stdin, stdout = (SimpleNamespace(buffer=io.BytesIO(data)) for data in (rows, b""))
        trace = Mock()
        trace.span.side_effect = lambda *args, **kwargs: nullcontext()
        args = SimpleNamespace(checkpoint=None, checkpoint_every=16, work_dir=None)
        result = {"returncode": 0}
        with (patch.object(execution, "TRACE", trace), patch.object(execution.sys, "stdin", stdin),
              patch.object(execution.sys, "stdout", stdout),
              patch.object(execution, "run_bundle", return_value=result) as run):
            execution._serve_slot(Mock(), args)
        self.assertEqual([call.args[0] for call in run.call_args_list], [payload] * 3)
        self.assertEqual([call.kwargs["job"] for call in trace.span.call_args_list], [*ids[:2], None])
        self.assertEqual([json.loads(row) for row in stdout.buffer.getvalue().splitlines()], [result] * 3)

    def test_dropped_trace_count_is_shared_between_producers(self):
        with patch.object(Trace, "_write"):
            trace = Trace("unused")
        self.addCleanup(trace.close)
        for _ in range(trace.pending.maxsize):
            trace.event("queued")

        def produce(_):
            for _ in range(1000):
                trace.event("discarded")

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(produce, range(8)))
        self.assertEqual(trace.dropped, 8000)

    def test_traces_commit_and_worker_for_one_job_without_its_contents(self):
        with local_temp('service-trace-') as scratch:
            folder = Path(scratch)
            prefix = folder / 'trace'
            with patch.dict(os.environ, {ENV: str(prefix)}), https_service(folder) as url:
                client = Client(url, _TOKENS['alpha'])
                request = _move(3, 4).request()
                request['files']['move.xd'] += '# trace-private-source-marker\n'
                job = client.submit(request, key='trace-private-idempotency-key')
                until = monotonic() + native_timeout(15)
                while monotonic() < until:
                    result = client.result(job['id'], wait_ms=500)
                    if result['state'] == 'succeeded':
                        break
                else:
                    self.fail('request did not finish')
                self.assertEqual(result['stdout'], '0 7\n')

                def read_visible():
                    return ''.join(path.read_text(encoding='utf-8') for path in folder.glob('trace.*.jsonl'))

                while monotonic() < until:
                    visible = read_visible()
                    if '"event":"slot.run_bundle"' in visible and '"event":"http.publish"' in visible:
                        break
                    sleep(.025)
                else:
                    self.fail('trace records did not flush')

            self.assertNotIn('trace-private-', visible)
            self.assertNotIn(_TOKENS['alpha'], visible)
            self.assertNotIn('move.xd', visible)
            records = [json.loads(row) for row in visible.splitlines()]
            spans = {row['event']: row for row in records if row.get('job') == job['id']}
            writes = {row['op']: row for row in records if row['event'] == 'sqlite.write' and
                      (row.get('job') == job['id'] or job['id'] in (row.get('jobs') or ()))}
            for op in ('submit', 'claim_many', 'finish'):
                row = writes[op]
                self.assertEqual(row['outcome'], 'committed')
                stamps = [row[key] for key in ('start_ns', 'begin_ns', 'acquired_ns', 'commit_ns', 'ns')]
                self.assertEqual(stamps, sorted(stamps))
            self.assertLessEqual(writes['claim_many']['ns'], spans['dispatch.receive']['ns'])
            self.assertLessEqual(spans['slot.run_bundle']['ns'], spans['slot.pipe']['ns'])
            self.assertLessEqual(writes['finish']['ns'], spans['http.publish']['ns'])
            response = next(row for row in records if row.get('job') == job['id'] and
                            row['event'] == 'http.response' and row['method'] == 'POST')
            tls = [row for row in records if row['event'] == 'http.tls' and row['ready'] and
                   row['conn'] == response['conn'] and row['thread'] == response['thread']]
            self.assertTrue(any(row['ns'] <= response['start_ns'] for row in tls))
