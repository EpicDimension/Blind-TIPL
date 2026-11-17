"""Small HTTP client for compiler jobs."""

from http.client import HTTPException
import json
import ssl
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .protocol import (MAX_RESULT_PAGE_LENGTH, RESULT_BYTES, RESULT_PAGE_BYTES, RESULT_PAGE_LENGTH,
                       encode, secret_digest)


class ClientError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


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
        if parsed.scheme == "https":
            handlers.append(HTTPSHandler(context=ssl.create_default_context()))
        self.opener = build_opener(*handlers)

    def request(self, path, payload=None, *, key=None, response_limit=RESULT_BYTES):
        headers = {"Authorization": f"Bearer {self.token}"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        if key is not None:
            headers["Idempotency-Key"] = key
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
                except (ValueError, KeyError, TypeError):
                    message = str(error)
                raise ClientError(error.code, message) from error
            with response:
                body = response.read(response_limit + 1)
        except HTTPException as error:
            raise ClientError(0, "invalid HTTP response from gateway") from error
        if len(body) > response_limit:
            raise ClientError(0, "gateway response is too large")
        return json.loads(body)

    def submit(self, payload, *, key=None):
        return self.request("/v1/jobs", payload, key=key)

    def job(self, job_id):
        return self.request(f"/v1/jobs/{job_id}")

    def result(self, job_id, *, wait_ms=0):
        if type(wait_ms) is not int or not 0 <= wait_ms <= 1000:
            raise ValueError("invalid result wait")
        suffix = f"?wait_ms={wait_ms}" if wait_ms else ""
        return self.request(f"/v1/jobs/{job_id}/result{suffix}")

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
        return self.request(f"/v1/jobs/{job_id}/result-page?{urlencode(query)}",
                            response_limit=RESULT_PAGE_BYTES)

    def cancel(self, job_id):
        return self.request(f"/v1/jobs/{job_id}/cancel", {})
