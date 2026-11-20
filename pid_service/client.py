"""Small HTTP client for compiler jobs."""

from collections import deque
from contextlib import contextmanager
from http.client import HTTPException, HTTPSConnection, RemoteDisconnected
import json
import ssl
from threading import Lock
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .protocol import (MAX_RESULT_PAGE_LENGTH, RESULT_BYTES, RESULT_PAGE_BYTES, RESULT_PAGE_LENGTH,
                       encode, identifier, job_id_segment, secret_digest)


_KEEP_IDLE = .2
_KEEP_CONNECTIONS = 4


class ClientError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _response_json(response, limit):
    length = response.length
    if length is not None and length > limit:
        raise ClientError(0, "gateway response is too large")
    body = response.read(limit + 1)
    if len(body) > limit:
        raise ClientError(0, "gateway response is too large")
    if length is None and not response.isclosed():
        # HTTPResponse.read(amt) may need one more read to observe EOF for
        # HTTP/1.0 bodies whose size is delimited by closing the connection.
        if response.read(1):
            raise HTTPException("incomplete response body")
    if (length is not None and len(body) != length) or not response.isclosed():
        raise HTTPException("incomplete response body")
    try:
        return json.loads(body)
    except (ValueError, RecursionError) as error:
        raise ClientError(0, "invalid JSON response from gateway") from error


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    def __init__(self, url, token, *, timeout=5):
        parsed = urlsplit(url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.query or parsed.fragment
                or parsed.path not in ("", "/")):
            raise ValueError("gateway URL must specify just its HTTP(S) origin")
        if parsed.scheme == "http" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("remote gateways require HTTPS")
        secret_digest(token)
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout
        handlers = [ProxyHandler({}), NoRedirect()]
        self._tls = ssl.create_default_context() if parsed.scheme == "https" else None
        if self._tls is not None:
            handlers.append(HTTPSHandler(context=self._tls))
        self.opener = build_opener(*handlers)
        self._host, self._port = parsed.hostname, parsed.port
        self._reads = deque()
        self._read_lock = Lock()
        self._read_session = None

    @contextmanager
    def read_session(self):
        """Reuse HTTPS reads while the caller owns this client session."""
        if self._tls is None:
            yield self
            return
        with self._read_lock:
            if self._read_session is not None:
                raise RuntimeError("a read session is already active")
            self._read_session = object()
        try:
            yield self
        finally:
            with self._read_lock:
                self._read_session = None
                while self._reads:
                    self._reads.popleft()[0].close()

    def _take_reader(self):
        now = monotonic()
        with self._read_lock:
            while self._reads and self._reads[0][1] <= now:
                self._reads.popleft()[0].close()
            connection = self._reads.pop()[0] if self._reads else None
            return self._read_session, connection

    def _read(self, path, response_limit=RESULT_BYTES):
        if self._read_session is None:
            return self.request(path, response_limit=response_limit)
        session, connection = self._take_reader()
        if session is None:
            return self.request(path, response_limit=response_limit)
        headers = {"Authorization": f"Bearer {self.token}", "Connection": "keep-alive"}
        while True:
            reused = connection is not None
            if not reused:
                connection = HTTPSConnection(self._host, self._port, context=self._tls, timeout=self.timeout)
            keep = False
            try:
                connection.request("GET", path, headers=headers)
                with connection.getresponse() as response:
                    success = 200 <= response.status < 300
                    limit = response_limit if success else 4096
                    if success:
                        value = _response_json(response, limit)
                    else:
                        body = response.read(limit + 1)
                    if not success:
                        message = f"HTTP Error {response.status}: {response.reason}"
                        try:
                            message = json.loads(body)["error"]
                        except (ValueError, KeyError, TypeError, RecursionError):
                            pass
                        raise ClientError(response.status, message)

                if not response.will_close and connection.sock is not None:
                    with self._read_lock:
                        if self._read_session is session and len(self._reads) < _KEEP_CONNECTIONS:
                            self._reads.append((connection, monotonic() + _KEEP_IDLE))
                            keep = True
                return value
            except (RemoteDisconnected, ConnectionError, ssl.SSLEOFError) as error:
                if not reused:
                    if isinstance(error, HTTPException):
                        raise ClientError(0, "invalid HTTP response from gateway") from error
                    raise
            except HTTPException as error:
                raise ClientError(0, "invalid HTTP response from gateway") from error
            finally:
                if not keep:
                    connection.close()
            connection = None

    def request(self, path, payload=None, *, key=None, response_limit=RESULT_BYTES):
        headers = {"Authorization": f"Bearer {self.token}"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        if key is not None:
            headers["Idempotency-Key"] = identifier(key)
        data = None if payload is None else encode(payload)
        request = Request(self.url + path, data=data, headers=headers)
        try:
            try:
                response = self.opener.open(request, timeout=self.timeout)
            except HTTPError as error:
                with error:
                    body = error.read(4096)
                try:
                    message = json.loads(body)["error"]
                except (ValueError, KeyError, TypeError, RecursionError):
                    message = str(error)
                raise ClientError(error.code, message) from error
            with response:
                return _response_json(response, response_limit)
        except HTTPException as error:
            raise ClientError(0, "invalid HTTP response from gateway") from error

    def submit(self, payload, *, key=None):
        return self.request("/v1/jobs", payload, key=key)

    def job(self, job_id):
        return self._read(f"/v1/jobs/{job_id_segment(job_id)}")

    def result(self, job_id, *, wait_ms=0):
        if type(wait_ms) is not int or not 0 <= wait_ms <= 1000:
            raise ValueError("invalid result wait")
        suffix = f"?wait_ms={wait_ms}" if wait_ms else ""
        return self._read(f"/v1/jobs/{job_id_segment(job_id)}/result{suffix}")

    def result_page(self, job_id, *, wait_ms=0, stdout_offset=0, stderr_offset=0,
                    limit=RESULT_PAGE_LENGTH):
        if type(wait_ms) is not int or not 0 <= wait_ms <= 1000:
            raise ValueError("invalid result wait")
        if type(limit) is not int or not 1 <= limit <= MAX_RESULT_PAGE_LENGTH:
            raise ValueError("invalid result page length")
        query = {"wait_ms": wait_ms, "limit": limit}
        for stream, offset in (("stdout_offset", stdout_offset), ("stderr_offset", stderr_offset)):
            if offset is not None and (type(offset) is not int or offset < 0):
                raise ValueError("invalid result offset")
            query[stream] = "null" if offset is None else min(offset, RESULT_BYTES)
        return self._read(f"/v1/jobs/{job_id_segment(job_id)}/result-page?{urlencode(query)}",
                          response_limit=RESULT_PAGE_BYTES)

    def cancel(self, job_id):
        return self.request(f"/v1/jobs/{job_id_segment(job_id)}/cancel", {})
