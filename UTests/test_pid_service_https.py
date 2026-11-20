"""Exercise the one-host PID service with real, authenticated HTTPS clients."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import http.client
from io import BytesIO, StringIO
import json
import os
from pathlib import Path, PurePosixPath
import signal
import ssl
import subprocess
import sys
from threading import Event, Thread
from time import monotonic, sleep, time
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from benchmark_pid_service import ProtocolError, Service, diagnostic_text
from d0 import Pool
from native_test_paths import native_timeout
from pid import Limits
from pid_service import server as gateway_module
from pid_service.__main__ import main, on_stop, tls_context
from pid_service.client import Client, ClientError
from pid_service.protocol import is_terminal
from pid_service.server import Gateway
from pid_service.store import SQLiteStore
from test_pid_service_acceptance import (
    INVALID_IMPORT, ORDERED, PARTIAL, ROOT, Case, compiler_reference, local_temp, native_engine,
)
from lifetime import start_worker


_TOKENS = {"alpha": "https-fixture-alpha", "beta": "https-fixture-beta"}
# Public, disposable certificate and key for this loopback test only.
_CERTIFICATE = """-----BEGIN CERTIFICATE-----
MIIBrjCCAVSgAwIBAgIUQHsVBgNKisgfmddeSJ+mYFGc+BAwCgYIKoZIzj0EAwIw
GzEZMBcGA1UEAwwQUElEIHRlc3QgZml4dHVyZTAeFw0yMDAxMDEwMDAwMDBaFw00
NTAxMDEwMDAwMDBaMBsxGTAXBgNVBAMMEFBJRCB0ZXN0IGZpeHR1cmUwWTATBgcq
hkjOPQIBBggqhkjOPQMBBwNCAASvf1R22qP/NjU+yyyZMBz7dfqZx5VU2lTjX9Dt
Qq5KyfyE1+w1U6JMddQ6He3vKBtH5hYkPNLj70VO3Xwlz+5bo3YwdDAaBgNVHREE
EzARhwR/AAABgglsb2NhbGhvc3QwEgYDVR0TAQH/BAgwBgEB/wIBADAOBgNVHQ8B
Af8EBAMCAYYwEwYDVR0lBAwwCgYIKwYBBQUHAwEwHQYDVR0OBBYEFDjlTI1Bcz+A
yq86dPv5bOg8X7uOMAoGCCqGSM49BAMCA0gAMEUCICCej/8Xoh0oFk9l0cKqQS1y
oepNGv7ZDVpcvs73YgiGAiEAoIbhzgTVPQ5U3ENnY3HlMDcdAJ2sfy46pxhDnZqx
vHA=
-----END CERTIFICATE-----
"""
_DISPOSABLE_KEY = """-----BEGIN PRIVATE KEY-----
MIGHAgEAMBMGByqGSM49AgEGCCqGSM49AwEHBG0wawIBAQQgEKXWGfxn6na6VWwe
vR1mj1nweUxAi40U3FdSpOYsYt2hRANCAASvf1R22qP/NjU+yyyZMBz7dfqZx5VU
2lTjX9DtQq5KyfyE1+w1U6JMddQ6He3vKBtH5hYkPNLj70VO3Xwlz+5b
-----END PRIVATE KEY-----
"""


@contextmanager
def https_temp(prefix):
    scratch = local_temp(prefix)
    try:
        yield Path(scratch.name)
    finally:
        # Windows may still be closing the slot's Job Object after the gateway exits.
        deadline = monotonic() + 2
        while True:
            try:
                scratch.cleanup()
                break
            except PermissionError as error:
                if getattr(error, 'winerror', None) != 32 or monotonic() >= deadline:
                    raise
                sleep(.02)


@contextmanager
def https_service(folder, executable=None, *, slots=1, fault=False):
    cert, key = folder / "cert.pem", folder / "key.pem"
    cert.write_text(_CERTIFICATE, encoding="ascii")
    key.write_text(_DISPOSABLE_KEY, encoding="ascii")
    tokens = folder / "tokens.json"
    tokens.write_text(json.dumps(_TOKENS), encoding="utf-8")
    args = [sys.executable, "-B", "-X", "utf8", "-m", "pid_service", "serve",
            "--host", "127.0.0.1", "--port", "0", "--slots", str(slots),
            "--db", str(folder / "jobs.sqlite"), "--tokens", str(tokens),
            "--tls-cert", str(cert), "--tls-key", str(key), "--work-dir", str(folder)]
    env = os.environ.copy()
    if executable is not None:
        args.extend(("--gmp", str(executable), "--cache-dir", str(folder / "cache"),
                     "--checkpoint-every", "1"))
    if fault:
        env.update(PID_TEST_WORKER_REQUEST="applyl0 0 1 2 5 2",
                   PID_TEST_WORKER_BOUNDARY="before_checkpoint")
    log = folder / "server.log"
    with (log.open("wb") as sink,
          patch.dict(os.environ, SSL_CERT_FILE=str(cert))):
        server = start_worker(subprocess.Popen, args, cwd=ROOT, stdin=subprocess.DEVNULL,
                              stdout=sink, stderr=subprocess.STDOUT, env=env)
        try:
            until = monotonic() + native_timeout(30)
            while server.poll() is None and monotonic() < until:
                lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
                if lines and lines[0].startswith("https://127.0.0.1:"):
                    url = lines[0]
                    try:
                        if Client(url, _TOKENS["alpha"]).request("/healthz") == {"status": "ok", "api": 1}:
                            break
                    except ssl.SSLError:
                        raise
                    except URLError as error:
                        if isinstance(error.reason, ssl.SSLError):
                            raise
                sleep(.025)
            else:
                raise AssertionError(log.read_text(encoding="utf-8", errors="replace"))
            yield url
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=native_timeout(8))
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=native_timeout(8))


def _move(x, y):
    return Case("move.xd", {
        "move.xd": f"program $move(x,y) {{ 0=[x,y] (x||y) }}\n$move({x},{y})\n",
    }, f"0 {x + y}\n", optimize=False)


class _TimedSocket:
    def __init__(self, clock, chunks, *, writes=()):
        self.clock = clock
        self.chunks = iter(chunks)
        self.writes = iter(writes)
        self.timeouts = []
        self.output = bytearray()
        self.closed = False

    def makefile(self, *_):
        return BytesIO()

    def setsockopt(self, *_):
        pass

    def settimeout(self, seconds):
        self.timeouts.append(seconds)

    def recv_into(self, buffer):
        delay, data = next(self.chunks)
        timeout = self.timeouts[-1]
        self.clock[0] += min(delay, timeout)
        if delay > timeout:
            raise TimeoutError
        buffer[:len(data)] = data
        return len(data)

    def send(self, data):
        delay, count = next(self.writes, (0, len(data)))
        timeout = self.timeouts[-1]
        self.clock[0] += min(delay, timeout)
        if delay > timeout:
            raise TimeoutError
        count = min(count, len(data))
        self.output.extend(data[:count])
        return count

    def sendall(self, data):
        while data:
            sent = self.send(data)
            if not sent:
                raise BrokenPipeError
            data = data[sent:]

    def shutdown(self, *_):
        pass

    def close(self):
        self.closed = True


class GatewayBoundaries(unittest.TestCase):
    def _process(self, clock, sock, store=None, tls=None):
        with (patch.object(gateway_module, "monotonic", side_effect=lambda: clock[0]),
              patch.object(gateway_module, "TRACE", None),
              Gateway(("127.0.0.1", 0), store, _TOKENS, max_requests=1, tls=tls) as gateway):
            self.assertTrue(gateway.requests.acquire(blocking=False))
            gateway.process_request_thread(sock, ("127.0.0.1", 0))
            self.assertTrue(sock.closed)
            self.assertTrue(gateway.requests.acquire(blocking=False))
            gateway.requests.release()

    def test_tls_and_header_share_the_total_budget(self):
        clock = [0]
        sock = _TimedSocket(clock, [(1, b"GET /healthz HTTP/1.0\r\n"), (1.1, b"\r\n")])

        def handshake():
            clock[0] += 2

        def wrap(request, *, server_side, do_handshake_on_connect):
            self.assertIs(request, sock)
            self.assertTrue(server_side)
            self.assertFalse(do_handshake_on_connect)
            clock[0] += 1
            return request

        sock.do_handshake = handshake
        tls = Mock(wrap_socket=wrap)
        self._process(clock, sock, tls=tls)
        self.assertEqual(sock.timeouts, [4, 2, 1])
        self.assertEqual(clock[0], 5)
        self.assertEqual(sock.output, b"")

    def test_headers_and_partial_body_share_the_response_budget(self):
        request = b"GET /healthz HTTP/1.0\r\n\r\n"
        clock = [0]
        sock = _TimedSocket(clock, [(0, request)], writes=((3, 4096), (1, 1), (2, 4096)))
        self._process(clock, sock)
        self.assertEqual(clock[0], gateway_module._WRITE_TIMEOUT)
        self.assertTrue(sock.output.endswith(b"\r\n\r\n{"))

    def test_storage_error_returns_unavailable_and_response_disconnect_is_quiet(self):
        request = self._read_fixture()
        store = Mock(spec=SQLiteStore)
        failed = OSError("fixture storage failure")
        store.get_status.side_effect = failed
        clock = [0]
        sock = _TimedSocket(clock, [(0, request)])
        with self.assertLogs(level="ERROR") as logged:
            self._process(clock, sock, store)
        self.assertIs(logged.records[0].exc_info[1], failed)
        self.assertTrue(sock.output.startswith(b"HTTP/1.0 503"), sock.output)
        self.assertIn(b"gateway unavailable", sock.output)
        self.assertNotIn(b"fixture storage failure", sock.output)

        store.get_status.side_effect = None
        store.get_status.return_value = {"id": "fixture", "state": "queued"}
        sock = _TimedSocket(clock, [(0, request)])
        sock.send = Mock(side_effect=BrokenPipeError("peer closed"))
        with self.assertNoLogs(level="ERROR"):
            self._process(clock, sock, store)
        sock.send.assert_called_once()

    def test_request_body_has_its_own_cumulative_budget(self):
        header = (f"POST /v1/jobs HTTP/1.0\r\nAuthorization: Bearer {_TOKENS['alpha']}\r\n"
                  "Content-Length: 2\r\n\r\n").encode("ascii")
        store = Mock(spec=SQLiteStore)
        for final_delay, expected in ((5, b""), (3, b"HTTP/1.0 400")):
            with self.subTest(final_delay=final_delay):
                clock = [0]
                sock = _TimedSocket(clock, [(4, header), (6, b"{"), (final_delay, b"}")])
                self._process(clock, sock, store)
                self.assertEqual(sock.timeouts[:3], [5, 10, 4])
                self.assertGreater(clock[0], 5)
                if expected:
                    self.assertTrue(sock.output.startswith(expected), sock.output)
                    self.assertIn(b"invalid bundle files", sock.output)
                else:
                    self.assertEqual(sock.output, expected)
                store.submit.assert_not_called()

    @staticmethod
    def _read_fixture():
        return (f"GET /v1/jobs/fixture HTTP/1.1\r\nAuthorization: Bearer {_TOKENS['alpha']}\r\n"
                "Connection: keep-alive\r\n\r\n").encode("ascii")

    def test_reused_request_has_its_own_cumulative_idle_budget(self):
        request = self._read_fixture()
        for delay, expected in ((.08, 2), (.16, 1)):
            with self.subTest(delay=delay):
                clock = [0]
                sock = _TimedSocket(clock, [(0, request), (.12, request[:12]),
                                             (delay, request[12:]), (0, b"")])
                sock.do_handshake = lambda: None
                store = Mock(spec=SQLiteStore)
                store.get_status.return_value = {"id": "fixture", "state": "queued"}
                tls = Mock(wrap_socket=Mock(return_value=sock))
                with (patch.object(gateway_module, "monotonic", side_effect=lambda: clock[0]),
                      patch.object(gateway_module, "TRACE", None),
                      Gateway(("127.0.0.1", 0), store, _TOKENS, max_requests=4, tls=tls) as gateway):
                    self.assertTrue(gateway.requests.acquire(blocking=False))
                    gateway.process_request_thread(sock, ("127.0.0.1", 0))
                    self.assertTrue(sock.closed)
                    self.assertTrue(gateway.keep_alive.acquire(blocking=False))
                    self.assertEqual(store.get_status.call_count, expected)
                    self.assertTrue(sock.output.startswith(b"HTTP/1.1 200"))
                    self.assertEqual(sock.output.count(b"HTTP/1.1 200"), expected)

    def test_reused_request_authenticates_each_request_and_checks_age(self):
        initial = self._read_fixture()
        for followup, age, expected in (
            (initial, .1, b""),
            (initial.replace(_TOKENS["alpha"].encode(), b"wrong-token"), 3, b"HTTP/1.0 401"),
            (initial.replace(b"GET /v1/jobs/fixture", b"POST /v1/jobs/fixture/cancel"), 3, b"HTTP/1.0 405"),
        ):
            with self.subTest(age=age):
                clock = [0]
                sock = _TimedSocket(clock, [(0, initial), (.11, followup)])
                sock.do_handshake = lambda: None
                store = Mock(spec=SQLiteStore)
                store.get_status.return_value = {"id": "fixture", "state": "queued"}
                tls = Mock(wrap_socket=Mock(return_value=sock))
                with (patch.object(gateway_module, "monotonic", side_effect=lambda: clock[0]),
                      patch.object(gateway_module, "TRACE", None),
                      patch.object(gateway_module, "_KEEP_AGE", age),
                      Gateway(("127.0.0.1", 0), store, _TOKENS, max_requests=4, tls=tls) as gateway):
                    self.assertTrue(gateway.requests.acquire(blocking=False))
                    gateway.process_request_thread(sock, ("127.0.0.1", 0))
                    self.assertTrue(sock.closed)
                    self.assertTrue(gateway.keep_alive.acquire(blocking=False))
                    store.get_status.assert_called_once()
                    store.cancel.assert_not_called()
                    self.assertTrue(sock.output.startswith(b"HTTP/1.1 200"))
                    if expected:
                        self.assertIn(expected, sock.output)
                    else:
                        self.assertEqual(sock.output.count(b"HTTP/1."), 1)

    def test_persistence_is_reserved_for_authenticated_tls_reads(self):
        request = self._read_fixture()
        mutations = (
            request.replace(b"GET ", b"POST "),
            request.replace(b"\r\n\r\n", b"\r\nContent-Length: 1\r\n\r\n"),
            request.replace(b"\r\n\r\n", b"\r\nExpect: 100-continue\r\n\r\n"),
            request.replace(b"\r\n\r\n", b"\r\nTransfer-Encoding: chunked\r\n\r\n"),
            request.replace(_TOKENS["alpha"].encode(), b"wrong-token"),
            request.replace(b"/v1/jobs/fixture", b"/healthz"),
        )
        for row in mutations:
            with self.subTest(method=row.split()[0]):
                clock = [0]
                sock = _TimedSocket(clock, [(0, row)])
                sock.do_handshake = lambda: None
                store = Mock(spec=SQLiteStore)
                store.get_status.return_value = {"id": "fixture", "state": "queued"}
                tls = Mock(wrap_socket=Mock(return_value=sock))
                sock.setsockopt = Mock()
                with (patch.object(gateway_module, "monotonic", side_effect=lambda: clock[0]),
                      patch.object(gateway_module, "TRACE", None),
                      Gateway(("127.0.0.1", 0), store, _TOKENS, max_requests=4, tls=tls) as gateway):
                    self.assertTrue(gateway.requests.acquire(blocking=False))
                    gateway.process_request_thread(sock, ("127.0.0.1", 0))
                    self.assertTrue(sock.closed)
                    sock.setsockopt.assert_not_called()
                    self.assertNotIn(b"Connection: keep-alive", sock.output)

    def test_tls_read_sessions_reuse_and_leave_capacity_available(self):
        with https_temp("service-https-read-") as folder:
            cert, key = folder / "cert.pem", folder / "key.pem"
            cert.write_text(_CERTIFICATE, encoding="ascii")
            key.write_text(_DISPOSABLE_KEY, encoding="ascii")
            tls = tls_context(cert, key)
            self.assertEqual(tls.minimum_version, ssl.TLSVersion.TLSv1_2)
            if hasattr(ssl, "OP_NO_RENEGOTIATION"):
                self.assertTrue(tls.options & ssl.OP_NO_RENEGOTIATION)
            store = SQLiteStore(folder / "queue.sqlite")
            job_id = store.submit("alpha", None, _move(3, 4).request())["id"]
            with (patch.dict(os.environ, SSL_CERT_FILE=str(cert)),
                  patch.object(gateway_module, "_KEEP_IDLE", 2),
                  patch.object(gateway_module, "_KEEP_REQUESTS", 4),
                  Gateway(("127.0.0.1", 0), store, _TOKENS, max_requests=4, tls=tls) as gateway):
                thread = Thread(target=gateway.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
                thread.start()
                try:
                    url = f"https://127.0.0.1:{gateway.server_port}"
                    with (Client(url, _TOKENS["alpha"]).read_session() as primary,
                          Client(url, _TOKENS["alpha"]).read_session() as secondary):
                        self.assertEqual(primary.job(job_id)["id"], job_id)
                        saved, = primary._reads
                        self.assertEqual(primary.result(job_id)["id"], job_id)
                        self.assertIs(primary._reads[0][0], saved[0])
                        # At most one of four accepted connections may idle.
                        self.assertEqual(secondary.result_page(job_id, limit=8)["id"], job_id)
                        self.assertEqual(len(secondary._reads), 0)
                        ticket = secondary.submit(_move(9, 5).request(), key="..")
                        self.assertEqual(ticket["state"], "queued")
                        # Closing the pooled socket simulates a post-response peer disconnect.
                        saved[0].sock.shutdown(2)
                        self.assertEqual(primary.job(job_id)["id"], job_id)
                        renewed = primary._reads[0][0]
                        self.assertIsNot(renewed, saved[0])
                        for _ in range(3):
                            self.assertEqual(primary.job(job_id)["id"], job_id)
                        self.assertEqual(len(primary._reads), 0)
                        self.assertEqual(primary.job(job_id)["id"], job_id)
                        connection, _ = primary._reads[0]
                        with (patch("pid_service.client.json.loads", side_effect=RecursionError),
                              self.assertRaises(ClientError) as rejected):
                            primary.job("missing")
                        self.assertEqual(rejected.exception.status, 404)
                        self.assertFalse(primary._reads)
                        self.assertIsNone(connection.sock)

                        self.assertEqual(primary.job(job_id)["id"], job_id)
                        gateway.begin_drain()
                        with self.assertRaisesRegex(ClientError, "draining") as drained:
                            primary.job(job_id)
                        self.assertEqual(drained.exception.status, 503)
                    self.assertEqual(len(primary._reads), 0)
                finally:
                    gateway.shutdown()
                    thread.join()

    def test_drain_waits_for_confirmed_submission_response(self):
        committed, release = Event(), Event()
        send = gateway_module.Handler._json
        drain_writes = Gateway.drain_writes
        payload = _move(3, 4).request()
        submission = None

        def pause_after_commit(handler, code, body):
            if code == 202:
                committed.set()
                if not release.wait(10):
                    raise AssertionError("submission response was not released")
            return send(handler, code, body)

        def serve_until_draining(gateway, *, poll_interval):
            nonlocal submission
            gateway.timeout = 5
            client = Client(f"http://127.0.0.1:{gateway.server_port}", _TOKENS["alpha"])
            submission = tasks.submit(client.submit, payload, key="drain-fixture")
            gateway.handle_request()
            self.assertTrue(committed.wait(5))
            gateway.begin_drain()
            with patch.object(gateway_module.Handler, "_body", side_effect=AssertionError("read late body")):
                late = tasks.submit(client.submit, payload, key="too-late")
                gateway.handle_request()
                with self.assertRaisesRegex(ClientError, "draining"):
                    late.result(timeout=5)

        def drain_confirmed(gateway, timeout):
            self.assertEqual(gateway.socket.fileno(), -1)
            self.assertFalse(drain_writes(gateway, 0))
            release.set()
            return drain_writes(gateway, timeout)

        with https_temp("gateway-drain-") as folder:
            queue = folder / "queue.sqlite"
            with (ThreadPoolExecutor(max_workers=2) as tasks, redirect_stdout(StringIO()),
                  patch.dict(os.environ, PID_SERVICE_TOKEN=_TOKENS["alpha"]),
                  patch("pid_service.__main__.Workers"),
                  patch.object(Gateway, "serve_forever", serve_until_draining),
                  patch.object(Gateway, "drain_writes", drain_confirmed),
                  patch.object(gateway_module.Handler, "_json", pause_after_commit)):
                try:
                    self.assertEqual(main(["serve", "--db", str(queue), "--port", "0"]), 0)
                finally:
                    release.set()
                ticket = submission.result(timeout=5)
                self.assertEqual(ticket["state"], "queued")
                self.assertEqual(SQLiteStore(queue).submit("default", "drain-fixture", payload)["id"], ticket["id"])

    def test_gateway_rejects_unsupported_addresses_and_query_keys(self):
        for host, port, tls, diagnostic in (
            ("::1", 0, None, "IPv4"),
            ("::1", 0, object(), "IPv4"),
            ("127.0.0.1", 65536, None, "port"),
            ("0.0.0.0", 0, None, "TLS"),
        ):
            with self.subTest(host=host, port=port, tls=tls):
                with self.assertRaisesRegex(ValueError, diagnostic):
                    Gateway((host, port), None, _TOKENS, tls=tls)

        header = (f"GET /v1/jobs/fixture/result?wait=500 HTTP/1.0\r\n"
                  f"Authorization: Bearer {_TOKENS['alpha']}\r\n\r\n").encode("ascii")
        clock = [0]
        sock = _TimedSocket(clock, [(0, header)])
        store = Mock(spec=SQLiteStore)
        self._process(clock, sock, store)
        self.assertTrue(sock.output.startswith(b"HTTP/1.0 400"), sock.output)
        self.assertIn(b"unknown result parameter", sock.output)
        store.get_result.assert_not_called()

    def test_job_route_validates_segments_and_preserves_project_names(self):
        store = Mock(spec=SQLiteStore)
        with Gateway(("127.0.0.1", 0), store, {".": "alpha", "..": "beta"}) as gateway:
            self.assertEqual([project for _, project in gateway.tokens], [".", ".."])
            handler = Mock(server=gateway, command="GET")
            handler._authenticate.return_value = "."
            for segment in (".", ".."):
                with self.subTest(segment=segment), self.assertRaisesRegex(ValueError, "invalid identifier"):
                    gateway_module.Handler._job(handler, ["v1", "jobs", segment], "", None)
            store.get_status.assert_not_called()

    def test_client_rejects_invalid_tokens_and_wraps_protocol_errors(self):
        for token in (None, "", "bad\ntoken", "non ascii \N{LATIN SMALL LETTER E WITH ACUTE}", "a" * 513):
            with self.subTest(token=token), self.assertRaisesRegex(ValueError, "invalid bearer token"):
                Client("http://127.0.0.1:9", token)

        client = Client("http://127.0.0.1:9", _TOKENS["alpha"])
        with patch.object(client.opener, "open", side_effect=http.client.BadStatusLine("fixture")):
            with self.assertRaises(ClientError) as caught:
                client.request("/healthz")
        self.assertEqual(caught.exception.status, 0)
        self.assertIsInstance(caught.exception.__cause__, http.client.BadStatusLine)

        stream = Mock(closed=False, read=Mock(side_effect=http.client.IncompleteRead(b"x")))
        failure = HTTPError(client.url, 503, "failure", {}, stream)
        with patch.object(client.opener, "open", side_effect=failure):
            with self.assertRaises(ClientError) as caught:
                client.request("/healthz")
        self.assertEqual(caught.exception.status, 0)
        self.assertIsInstance(caught.exception.__cause__, http.client.IncompleteRead)
        stream.close.assert_called_once()

    def test_cli_preflight_errors_and_signal_restoration(self):
        for args, diagnostic in (
            (["--port", "70000"], "port must be between"),
            (["--host", "::1"], "requires an IPv4"),
        ):
            errors = StringIO()
            with (self.subTest(args=args), redirect_stderr(errors),
                  patch("pid_service.store.SQLiteStore") as store, self.assertRaises(SystemExit) as caught):
                main(["serve", "--db", "unused.sqlite", *args])
            self.assertEqual(caught.exception.code, 2)
            self.assertIn(diagnostic, errors.getvalue())
            store.assert_not_called()

        with https_temp("service-mariadb-config-") as folder:
            config = folder / "config.json"
            for document, diagnostic in (
                ("[]", "--mariadb-config must contain a JSON object"),
                ('{"unknown":1}', "invalid MariaDB connection options"),
            ):
                config.write_text(document, encoding="utf-8")
                errors = StringIO()
                with (self.subTest(document=document), redirect_stderr(errors),
                      patch("pid_service.mariadb.MariaDBStore", side_effect=TypeError("fixture")),
                      self.assertRaises(SystemExit) as caught):
                    main(["serve", "--mariadb-config", str(config)])
                self.assertEqual(caught.exception.code, 2)
                self.assertIn(diagnostic, errors.getvalue())

        original = signal.getsignal(signal.SIGINT)
        calls = []

        def drain():
            calls.append(True)
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)

        with on_stop(drain):
            installed = signal.getsignal(signal.SIGINT)
            installed(signal.SIGINT, None)
            installed(signal.SIGINT, None)
        self.assertEqual(calls, [True])
        self.assertIs(signal.getsignal(signal.SIGINT), original)

    def test_benchmark_bounds_success_response(self):
        service = Service("http://127.0.0.1:9", _TOKENS["alpha"], 0, 5)
        response = MagicMock(status=200)
        response.__enter__.return_value = response
        response.read.return_value = b'"too large"'
        connection = Mock(getresponse=Mock(return_value=response))
        with (patch("benchmark_pid_service.RESULT_BYTES", 10),
              patch.object(service, "connection", return_value=connection)):
            with self.assertRaisesRegex(ProtocolError, "gateway response is too large"):
                service.request("/healthz")
        response.read.assert_called_once_with(11)
        connection.close.assert_called_once()


class HttpsAcceptance(unittest.TestCase):
    def native(self):
        gmp = native_engine()
        if gmp is None:
            self.skipTest("build d0 or set D0_CPP_EXE")
        return gmp

    def _wait(self, client, job):
        deadline = monotonic() + native_timeout(45)
        while not is_terminal(job["state"]):
            if monotonic() >= deadline:
                self.fail(f'job {job["id"]} never reached a terminal state')
            sleep(.025)
            job = client.job(job["id"])
        return client.result(job["id"])

    def _assert_reference(self, result, case, reference):
        self.assertEqual(result["state"], "failed" if case.returncode else "succeeded")
        observed = result["stdout"], diagnostic_text(result["stderr"], case.files), result["returncode"]
        self.assertEqual(observed, reference)

    def _parity(self, executable):
        cases = (ORDERED, INVALID_IMPORT, PARTIAL)
        references = [compiler_reference(case, executable) for case in cases]
        with https_temp("service-https-") as folder:
            with https_service(folder, executable, slots=2) as url:
                endpoint = urlsplit(url)
                conn = http.client.HTTPSConnection(
                    endpoint.hostname, endpoint.port, timeout=native_timeout(5),
                    context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
                )
                try:
                    with self.assertRaises(ssl.SSLCertVerificationError):
                        conn.request("GET", "/healthz")
                finally:
                    conn.close()
                with self.assertRaises(ClientError) as unauthorized:
                    Client(url, "wrong-token").submit(ORDERED.request())
                self.assertEqual(unauthorized.exception.status, 401)

                def evaluate(item):
                    index, case = item
                    project = "alpha" if index % 2 == 0 else "beta"
                    client = Client(url, _TOKENS[project])
                    ticket = client.submit(case.request())
                    return project, self._wait(client, ticket)

                with ThreadPoolExecutor(max_workers=2) as threads:
                    results = list(threads.map(evaluate, enumerate(cases)))
                for case, reference, (project, result) in zip(cases, references, results):
                    with self.subTest(case=case.entry, code=case.returncode):
                        self._assert_reference(result, case, reference)
                        other = "alpha" if project == "beta" else "beta"
                        with self.assertRaises(ClientError) as isolated:
                            Client(url, _TOKENS[other]).job(result["id"])
                        self.assertEqual(isolated.exception.status, 404)

                # Also use the packaged client CLI with the server's test CA.
                for name, source in ORDERED.files.items():
                    target = folder / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(source.encode("utf-8"))
                entry = PurePosixPath(ORDERED.entry)
                command = [sys.executable, "-B", "-X", "utf8", "-m", "pid_service", "run",
                           str(folder / entry), "--url", url, "--no-optimize"]
                for name in ORDERED.files:
                    if name != ORDERED.entry:
                        command.extend(("--include", PurePosixPath(name).relative_to(entry.parent).as_posix()))
                cli = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                                     timeout=native_timeout(45), env=dict(os.environ, PID_SERVICE_TOKEN=_TOKENS["alpha"]))
                self.assertEqual((cli.stdout, cli.stderr, cli.returncode), references[0])

    def test_python_https_matches_compiler_cli(self):
        self._parity(None)

    def test_gmp_https_matches_compiler_cli(self):
        self._parity(self.native())

    def test_native_oom_and_expired_lease_recover_over_https(self):
        gmp = self.native()
        warm, failed, recovered = _move(3, 4), _move(5, 2), _move(9, 4)
        references = [compiler_reference(case, gmp) for case in (warm, recovered)]
        with https_temp("service-https-recovery-") as folder:
            with https_service(folder, gmp, fault=True) as url:
                client = Client(url, _TOKENS["alpha"])
                ticket = client.submit(warm.request(), key="durable")
                self._assert_reference(self._wait(client, ticket), warm, references[0])
                error = self._wait(client, client.submit(failed.request()))
                self.assertEqual((error["returncode"], error["state"], error["reason"]), (2, "failed", "oom"))
                self.assertIn("ran out of memory", error["stderr"])
                self._assert_reference(self._wait(client, client.submit(recovered.request())), recovered, references[1])

            cache, = (folder / "cache").glob("*.sqlite")
            plan = Pool().load(cache, programs=[7])
            self.assertIn((7, Limits()), plan._analyses)
            stop = plan.analyze(7).evaluate((3, 4), 1 << 96, stop_variable=0)
            self.assertEqual((stop.values, stop.first_zero, stop.terminated), ((0, 7), 1, True))

            # Create an abandoned lease in the same queue using the store API.
            db = folder / "jobs.sqlite"
            abandoned = SQLiteStore(db, clock=lambda: time() - 20)
            waiting = abandoned.submit("alpha", "abandoned", recovered.request())
            old = abandoned.claim("previous-process", 5)
            self.assertEqual(old["id"], waiting["id"])
            with https_service(folder, gmp) as url:
                client = Client(url, _TOKENS["alpha"])
                persisted = client.submit(warm.request(), key="durable")
                self.assertEqual(persisted["id"], ticket["id"])
                self._assert_reference(self._wait(client, persisted), warm, references[0])
                self._assert_reference(self._wait(client, client.job(waiting["id"])), recovered, references[1])
                self.assertFalse(SQLiteStore(db).finish(
                    old["id"], old["attempt"], "succeeded", {"returncode": 0}))

    def test_worker_control_is_absent_from_the_network_api(self):
        with https_temp("service-https-api-") as folder:
            with https_service(folder) as url:
                client = Client(url, _TOKENS["alpha"])
                for action in ("claim", "heartbeat", "finish"):
                    with self.subTest(action=action), self.assertRaises(ClientError) as absent:
                        client.request(f"/v1/worker/{action}", {})
                    self.assertEqual(absent.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
