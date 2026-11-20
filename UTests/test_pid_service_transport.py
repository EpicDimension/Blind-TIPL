"""Check response framing before accepting a potentially committed operation."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
import unittest
from unittest.mock import patch

from pid_service.client import Client, ClientError
from pid_service.protocol import encode, identifier
from pid_service.server import Handler
import test_pid_service_delivery as delivery


@contextmanager
def response_server(body, *, length=None, chunked=False):
    class Response(BaseHTTPRequestHandler):
        def do_GET(self):
            self.answer()

        def do_POST(self):
            size = int(self.headers.get("Content-Length", 0))
            self.rfile.read(size)
            self.answer()

        def answer(self):
            self.send_response(200)
            if chunked:
                self.send_header("Transfer-Encoding", "chunked")
            elif length is not None:
                self.send_header("Content-Length", str(length))
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
            self.close_connection = True

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Response) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        try:
            yield Client(f"http://127.0.0.1:{server.server_port}", "fixture")
        finally:
            server.shutdown()
            thread.join()


class ResponseFramingTests(unittest.TestCase):
    def test_client_checks_identifiers_before_using_transport(self):
        client = Client("http://127.0.0.1:1234", "fixture")
        with (patch.object(client, "_read") as read,
              patch.object(client.opener, "open") as send):
            for operation in ("job", "result", "result_page", "cancel"):
                for value in ("invalid identifier", ".", ".."):
                    with self.subTest(operation=operation, value=value):
                        with self.assertRaisesRegex(ValueError, "invalid identifier"):
                            getattr(client, operation)(value)
            with self.assertRaisesRegex(ValueError, "invalid identifier"):
                client.submit({}, key="invalid identifier")
            read.assert_not_called()
            send.assert_not_called()
            for value in (".", ".."):
                self.assertEqual(identifier(value), value)
            client.job("build.v1")
            read.assert_called_once_with("/v1/jobs/build.v1")

    def test_parser_recursion_error_is_reported_as_client_error(self):
        body = b'{}'
        with response_server(body, length=len(body)) as client:
            with patch('pid_service.client.json.loads', side_effect=RecursionError):
                with self.assertRaisesRegex(ClientError, "invalid JSON response"):
                    client.job("fixture")

    def test_framing_failure_is_client_error_for_read_and_submit(self):
        cases = (
            (b'{"id":', 50, False),
            (b'{"id":"valid-json"}', 50, False),
            (b'2\r\n{}\r\n', None, True),
            (b'\xff', 1, False),
            (b'not JSON', 8, False),
        )
        for body, length, chunked in cases:
            for operation in ("job", "submit"):
                with self.subTest(body=body, operation=operation):
                    with response_server(body, length=length, chunked=chunked) as client:
                        method = getattr(client, operation)
                        value = "fixture" if operation == "job" else {}
                        with self.assertRaises(ClientError) as error:
                            method(value)
                        self.assertEqual(error.exception.status, 0)

    def test_valid_close_delimited_and_sized_json_are_accepted(self):
        expected = {"id": "fixture"}
        body = json.dumps(expected).encode("utf-8")
        for length in (None, len(body)):
            with self.subTest(length=length), response_server(body, length=length) as client:
                self.assertEqual(client.job("fixture"), expected)
                self.assertEqual(client.submit({}), expected)


class UncertainSubmissionTests(unittest.TestCase):
    setUp = delivery.ResultDelivery.setUp

    def test_truncated_committed_submission_keeps_its_idempotency_key(self):
        original = Handler._json
        submissions = []

        def truncate_once(handler, status, value):
            if handler.command == "POST":
                submissions.append(value["id"])
                if len(submissions) == 1:
                    data = encode(value)
                    handler.send_response(status)
                    handler.send_header("Content-Length", str(len(data) + 1))
                    handler.end_headers()
                    handler.wfile.write(data)
                    handler.wfile.flush()
                    handler.close_connection = True
                    return
            return original(handler, status, value)

        payload = {"entry": "main.xd", "files": {"main.xd": "7\n"}, "optimize": False}
        with patch.object(Handler, "_json", truncate_once):
            with self.assertRaises(ClientError) as raised:
                self.client.submit(payload, key="same-uncertain-request")
            self.assertEqual(raised.exception.status, 0)
            self.assertEqual(len(submissions), 1)
            ticket = self.client.submit(payload, key="same-uncertain-request")
        self.assertEqual(submissions, [ticket["id"], ticket["id"]])
        self.assertEqual(len(self.store.waiting(10)), 1)


if __name__ == "__main__":
    unittest.main()
