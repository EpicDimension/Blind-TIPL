"""Versioned gateway for authenticated compiler clients."""

from contextlib import ExitStack, contextmanager
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BufferedReader, RawIOBase
import json
import logging
import socket
from itertools import count
from threading import BoundedSemaphore, Condition, Event, Lock, local
from time import monotonic, perf_counter_ns
from urllib.parse import parse_qs, urlsplit

from .protocol import (MAX_RESULT_PAGE_LENGTH, REQUEST_BYTES, RESULT_BYTES,
                       RESULT_PAGE_LENGTH, encode, identifier, is_terminal, job_id_segment, secret_digest, status,
                       validate_bundle)
from .result_pages import slice_result
from .store import CapacityError, ConflictError
from .trace import TRACE


_HEADER_TIMEOUT = 5
_BODY_TIMEOUT = 10
_WRITE_TIMEOUT = 5
_KEEP_IDLE = .25
_KEEP_AGE = 3
_KEEP_REQUESTS = 32


def _remaining(deadline, phase="request read"):
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise TimeoutError(f"{phase} deadline exceeded")
    return seconds


class _RequestReader(RawIOBase):
    def __init__(self, connection, deadline):
        self.connection = connection
        self.deadline = deadline

    def readable(self):
        return True

    def readinto(self, buffer):
        self.connection.settimeout(_remaining(self.deadline))
        size = self.connection.recv_into(buffer)
        _remaining(self.deadline)
        return size


class _ResponseWriter(RawIOBase):
    def __init__(self, connection):
        self.connection = connection
        self.deadline = None

    def writable(self):
        return True

    def write(self, data):
        if self.deadline is None:
            self.deadline = monotonic() + _WRITE_TIMEOUT
        with memoryview(data) as view:
            sent = 0
            while sent < len(view):
                self.connection.settimeout(_remaining(self.deadline, "response write"))
                size = self.connection.send(view[sent:])
                if not size:
                    raise BrokenPipeError("incomplete gateway response")
                sent += size
            return sent


class HttpError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class _BodyReadFailed(Exception):
    """The request transport failed before a complete body was available."""


def validate_address(host, port, tls):
    if not isinstance(host, str) or ":" in host:
        raise ValueError("the gateway requires an IPv4 address or IPv4 hostname")
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("gateway port must be between 0 and 65535")
    if tls is None and host.lower() not in ("127.0.0.1", "localhost"):
        raise ValueError("a gateway bound outside loopback requires TLS")


def _result_body(job_id, state, result):
    if result is None:
        result = {"stdout": "", "stderr": "", "returncode": 130, "reason": "cancelled"}
    return {**result, "id": job_id, "state": state}


def _query_number(query, name, default, maximum, *, minimum=0, nullable=False):
    values = query.get(name)
    if values is None:
        return default
    value = values[0]
    if len(values) == 1:
        if nullable and value == "null":
            return None
        if len(value) <= len(str(maximum)) and value.isascii() and value.isdecimal():
            number = int(value)
            if minimum <= number <= maximum:
                return number
    bounds = f"between {minimum} and {maximum}"
    raise ValueError(f"{name} must be {bounds}" + (" or null" if nullable else ""))


class _ResultWaiter(Event):
    body = None


class ResultWaits:
    def __init__(self, limit, *, track_local=False):
        self.capacity = BoundedSemaphore(limit)
        self.lock = Lock()
        self.pending = {}
        self.recent = {} if track_local else None

    def _remember(self, key, deadline):
        self.recent[key] = deadline
        if len(self.recent) > 512:
            del self.recent[next(iter(self.recent))]

    def admitted(self, project, job_id):
        if self.recent is not None:
            key = project, job_id
            with self.lock:
                if key not in self.recent:
                    self._remember(key, monotonic() + 2)

    @contextmanager
    def subscribe(self, project, job_id, milliseconds):
        if not milliseconds or not self.capacity.acquire(blocking=False):
            yield None, False
            return
        key = project, job_id
        waiter = _ResultWaiter()
        try:
            with self.lock:
                self.pending.setdefault(key, set()).add(waiter)
                local = self.recent is not None and self.recent.get(key, 0) > monotonic()
            yield waiter, local
        finally:
            with self.lock:
                waiters = self.pending.get(key)
                if waiters is not None:
                    waiters.discard(waiter)
                    if not waiters:
                        del self.pending[key]
            self.capacity.release()

    def publish(self, project, job_id, state, result):
        key = project, job_id
        with self.lock:
            waiters = self.pending.pop(key, ())
            if self.recent is not None:
                # Prevent a late admission notice from masking a result which
                # was already published between submit's commit and its reply.
                self._remember(key, 0)
        if waiters:
            body = _result_body(job_id, state, result)
            for waiter in waiters:
                waiter.body = body
                waiter.set()
        if TRACE is not None:
            TRACE.event('http.publish', job=job_id, waiters=len(waiters))


class Gateway(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, address, store, tokens, *, max_pending=256,
                 max_requests=64, tls=None, wake=None, result_grace=.05, read_result=None):
        validate_address(*address, tls)
        self.store = store
        self.read_result = read_result
        self.tokens = [(secret_digest(token), identifier(project)) for project, token in tokens.items()]
        digests = [token for token, _ in self.tokens]
        if len(set(digests)) != len(digests):
            raise ValueError("project tokens must be distinct")
        self.max_pending = max_pending
        self.requests = BoundedSemaphore(max_requests)
        self.keep_alive = BoundedSemaphore(max_requests // 4)
        self.results = ResultWaits(max_requests // 2, track_local=bool(result_grace))
        self.result_grace = result_grace
        self.result_grace_lock = Lock()
        self.tls = tls
        self.wake = wake
        self._writes = Condition()
        self._active_writes = 0
        self._draining = False
        self.request_thread = local()
        if TRACE is not None:
            self.trace_ids = count(1)
            self.trace_connections = {}
        super().__init__(address, Handler)

    @contextmanager
    def writing(self):
        with self._writes:
            if self._draining:
                raise HttpError(503, "gateway is draining")
            self._active_writes += 1
        try:
            yield
        finally:
            with self._writes:
                self._active_writes -= 1
                if not self._active_writes:
                    self._writes.notify_all()

    def begin_drain(self):
        with self._writes:
            self._draining = True

    def drain_writes(self, timeout):
        self.begin_drain()
        with self._writes:
            return self._writes.wait_for(lambda: not self._active_writes, timeout)

    def process_request(self, request, address):
        if TRACE is not None:
            conn = next(self.trace_ids)
            TRACE.event('http.accept', conn=conn)
        if not self.requests.acquire(blocking=False):
            if TRACE is not None:
                TRACE.event('http.shed', conn=conn)
            self.shutdown_request(request)
            return
        try:
            if TRACE is not None:
                self.trace_connections[request] = conn
            super().process_request(request, address)
        except BaseException:
            if TRACE is not None:
                self.trace_connections.pop(request, None)
            self.requests.release()
            raise

    def process_request_thread(self, request, address):
        try:
            deadline = self.request_thread.deadline = monotonic() + _HEADER_TIMEOUT
            if TRACE is not None:
                conn = self.trace_connections.pop(request)
                self.request_thread.conn = conn
                TRACE.event('http.thread', conn=conn)
            if self.tls is not None:
                started = perf_counter_ns() if TRACE is not None else None
                ready = False
                try:
                    request = self.tls.wrap_socket(request, server_side=True, do_handshake_on_connect=False)
                    request.settimeout(_remaining(deadline))
                    request.do_handshake()
                    ready = True
                except OSError:
                    request.close()
                    return
                finally:
                    if TRACE is not None:
                        TRACE.event('http.tls', start_ns=started, conn=conn, ready=ready)
            super().process_request_thread(request, address)
        finally:
            self.requests.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "PIDService/1"
    sys_version = ""
    rbufsize = 0

    def setup(self):
        super().setup()
        self.rfile.close()
        self.wfile.close()
        # One readline() or read() can refill the buffer several times.
        # Apply the remaining phase budget to each refill.
        self.rfile = BufferedReader(_RequestReader(self.connection, self.server.request_thread.deadline))
        self.wfile = _ResponseWriter(self.connection)
        self.kept = False
        self.cutoff = self.rfile.raw.deadline - _HEADER_TIMEOUT + _KEEP_AGE
        self.request_count = 0

    def finish(self):
        try:
            super().finish()
        finally:
            if self.kept:
                self.server.keep_alive.release()

    def handle_one_request(self):
        if self.kept:
            self.rfile.raw.deadline = min(monotonic() + _KEEP_IDLE, self.cutoff)
        self.wfile.deadline = None
        # Errors in parsing, routing, or writing always close a reused connection.
        self.protocol_version = "HTTP/1.0"
        super().handle_one_request()

    def parse_request(self):
        parsed = super().parse_request()
        if parsed:
            _remaining(self.rfile.raw.deadline)
        return parsed

    def log_message(self, format, *args):
        logging.debug("HTTP %s", format % args)

    def _reuse(self, code):
        if (self.server._draining or self.server.tls is None
                or self.command != "GET" or self.request_version != "HTTP/1.1"
                or self.headers.get_all("Connection") != ["keep-alive"]
                or self.headers.get("Transfer-Encoding") is not None
                or self.headers.get("Expect") is not None
                or self.headers.get_all("Content-Length", []) not in ([], ["0"])
                or not self.authenticated or code not in (200, 202) or self.request_count >= _KEEP_REQUESTS
                or monotonic() >= self.cutoff):
            return False
        if not self.kept and self.server.keep_alive.acquire(blocking=False):
            self.kept = True
            # The TLS headers and JSON are separate writes. Send both promptly.
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return self.kept

    def _json(self, code, value):
        self.request_count += 1
        self.close_connection = not self._reuse(code)
        if not self.close_connection:
            self.protocol_version = "HTTP/1.1"
        started = perf_counter_ns() if TRACE is not None else None
        data = encode(value)
        encoded = perf_counter_ns() if TRACE is not None else None
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if not self.close_connection:
            self.send_header("Connection", "keep-alive")
        self.end_headers()
        self.wfile.write(data)
        if TRACE is not None:
            TRACE.event('http.send', job=self.trace_job, conn=self.trace_conn,
                        request=self.trace_request, start_ns=started, encoded_ns=encoded)

    def _body(self):
        if self.headers.get("Transfer-Encoding") is not None:
            raise HttpError(400, "transfer encoding is unsupported")
        sizes = self.headers.get_all("Content-Length", [])
        if (len(sizes) != 1 or len(sizes[0]) > 12 or not sizes[0].isascii()
                or not sizes[0].isdecimal()):
            raise HttpError(411, "content length is required")
        size = int(sizes[0])
        if size > REQUEST_BYTES:
            raise HttpError(413, "request is too large")
        deadline = self.rfile.raw.deadline = monotonic() + _BODY_TIMEOUT
        try:
            data = self.rfile.read(size)
            _remaining(deadline)
        except OSError as error:
            raise _BodyReadFailed from error
        if len(data) != size:
            raise HttpError(400, "incomplete request")
        try:
            body = json.loads(data.decode("utf-8"))
        except (ValueError, RecursionError) as error:
            raise HttpError(400, "invalid JSON") from error
        if not isinstance(body, dict):
            raise HttpError(400, "expected a JSON object")
        return body

    def _authenticate(self):
        bearer = self.headers.get_all("Authorization", [])
        if len(bearer) != 1 or not bearer[0].startswith("Bearer "):
            raise HttpError(401, "bearer token required")
        try:
            candidate = secret_digest(bearer[0][7:])
        except ValueError as error:
            raise HttpError(401, "invalid bearer token") from error
        for digest, project in self.server.tokens:
            if compare_digest(candidate, digest):
                return project
        raise HttpError(401, "invalid bearer token")

    def _lookup_result(self, project, job_id, query, *, paged=False):
        query = parse_qs(query, keep_blank_values=True, max_num_fields=16)
        allowed = {"wait_ms"}
        if paged:
            allowed.update(("limit", "stdout_offset", "stderr_offset"))
        if query.keys() - allowed:
            raise ValueError("unknown result page parameter" if paged else "unknown result parameter")
        milliseconds = _query_number(query, "wait_ms", 0, 1000)
        store = self.server.store
        read = self.server.read_result or store.get_result
        page = {}
        options = {"request": self.trace_request if TRACE is not None else None}
        if paged:
            page = {
                "stdout_offset": _query_number(query, "stdout_offset", 0, RESULT_BYTES, nullable=True),
                "stderr_offset": _query_number(query, "stderr_offset", 0, RESULT_BYTES, nullable=True),
                "limit": _query_number(query, "limit", RESULT_PAGE_LENGTH, MAX_RESULT_PAGE_LENGTH, minimum=1),
            }
            read = self.server.store.get_result_page
            options["include_terminal_status"] = False
        with self.server.results.subscribe(project, job_id, milliseconds) as (waiter, local):
            deadline = monotonic() + milliseconds / 1000 if waiter is not None else 0
            # Under continuous load, let later polls inspect SQLite directly
            # rather than releasing a group of short waits at once.
            if local and self.server.result_grace_lock.acquire(blocking=False):
                if TRACE is not None:
                    self.trace_job = job_id
                try:
                    if self._wait_result(waiter, min(milliseconds / 1000, self.server.result_grace), 'admission'):
                        return 200, slice_result(waiter.body, **page) if paged else waiter.body
                finally:
                    self.server.result_grace_lock.release()
            job = read(project, job_id, **options, **page)
            if job is None:
                raise HttpError(404, "job not found")
            if TRACE is not None:
                self.trace_job = job_id
                self.trace_result = 'sqlite'
            if waiter is not None and not is_terminal(job["state"]):
                if self._wait_result(waiter, max(0, deadline - monotonic()), 'sqlite'):
                    return 200, slice_result(waiter.body, **page) if paged else waiter.body
                job = read(project, job_id, **options, **page)
                if job is None:
                    raise HttpError(404, "job not found")
        if not is_terminal(job["state"]):
            return 202, status(job)
        body = _result_body(job_id, job['state'], job['result'])
        return 200, slice_result(body, **page) if paged and job['result'] is None else body

    def _wait_result(self, waiter, seconds, phase):
        started = perf_counter_ns() if TRACE is not None else None
        signalled = waiter.wait(seconds)
        if TRACE is not None:
            TRACE.event('http.result_wait', start_ns=started, job=self.trace_job,
                        conn=self.trace_conn, request=self.trace_request, signalled=signalled, phase=phase)
            if signalled:
                self.trace_result = 'publish'
        return signalled

    def _job(self, path, query, response_scope):
        project = self._authenticate()
        self.authenticated = True
        store = self.server.store
        if len(path) == 2:
            if self.command != "POST":
                raise HttpError(405, "use POST")
            keys = self.headers.get_all("Idempotency-Key", [])
            if len(keys) > 1:
                raise ValueError("only one idempotency key is permitted")
            key = identifier(keys[0]) if keys else None
            started = perf_counter_ns() if TRACE is not None else None
            payload = validate_bundle(self._body())
            validated = perf_counter_ns() if TRACE is not None else None
            response_scope.enter_context(self.server.writing())
            job = store.submit(project, key, payload, max_pending=self.server.max_pending)
            if TRACE is not None:
                self.trace_job = job['id']
                TRACE.event('http.submit', start_ns=started, validated_ns=validated,
                            conn=self.trace_conn, request=self.trace_request, job=self.trace_job)
            if job["state"] == "queued":
                self.server.results.admitted(project, job['id'])
                if self.server.wake is not None:
                    self.server.wake(job)
            return 202, status(job)
        job_id = job_id_segment(path[2])
        if len(path) == 4 and path[3] == "cancel" and self.command == "POST":
            response_scope.enter_context(self.server.writing())
            job = store.cancel(project, job_id)
            if job is None:
                raise HttpError(404, "job not found")
            if TRACE is not None:
                self.trace_job = job['id']
            self.server.results.publish(project, job_id, job['state'], job['result'])
            return 200, status(job)
        if self.command != "GET":
            raise HttpError(404, "unknown route")
        if len(path) == 4:
            if path[3] in ("result", "result-page"):
                return self._lookup_result(project, job_id, query, paged=path[3] == "result-page")
            raise HttpError(404, "unknown route")
        request = self.trace_request if TRACE is not None else None
        job = store.get_status(project, job_id, request=request)
        if job is None:
            raise HttpError(404, "job not found")
        if TRACE is not None:
            self.trace_job = job['id']
        return 200, status(job)

    def _route(self, response_scope):
        request = urlsplit(self.path)
        path = request.path.removeprefix("/").split("/")
        if path == ["healthz"] and self.command == "GET":
            return 200, {"status": "ok", "api": 1}
        if path[:2] == ["v1", "jobs"] and len(path) <= 4:
            return self._job(path, request.query, response_scope)
        raise HttpError(404, "unknown route")

    def _handle(self):
        self.authenticated = False
        if TRACE is not None:
            started = perf_counter_ns()
            self.trace_job = None
            self.trace_result = None
            self.trace_conn = self.server.request_thread.conn
            self.trace_request = next(self.server.trace_ids)
        code = None
        response_scope = ExitStack()
        try:
            try:
                if self.server._draining:
                    raise HttpError(503, "gateway is draining")
                if self.kept and self.command != "GET":
                    raise HttpError(405, "reused connections accept only reads")
                code, body = self._route(response_scope)
            except HttpError as error:
                code, body = error.status, {"error": str(error)}
            except ConflictError as error:
                code, body = 409, {"error": str(error)}
            except CapacityError as error:
                code, body = 429, {"error": str(error)}
            except (ValueError, RecursionError) as error:
                code, body = 400, {"error": str(error)}
            except _BodyReadFailed:
                self.close_connection = True
                return
            except Exception:
                logging.exception("gateway request failed")
                code, body = 503, {"error": "gateway unavailable"}
            self._json(code, body)
        except OSError:
            self.close_connection = True
        finally:
            # A write remains in flight through the delivery of its response.
            response_scope.close()
            if TRACE is not None:
                TRACE.event('http.response', start_ns=started, conn=self.trace_conn,
                            request=self.trace_request, job=self.trace_job, method=self.command,
                            status=code, result_source=self.trace_result)

    do_POST = _handle
    do_GET = _handle
