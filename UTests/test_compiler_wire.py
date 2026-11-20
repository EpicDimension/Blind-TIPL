"""Check the negotiated compiler wire with an independent binary encoder."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from io import BytesIO
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from compiler.backends import GmpEvaluator, WorkerExited, WorkerMemoryError
from compiler.decimal_io import format_decimal
from d0 import Pool
from native_test_paths import BUILD, native_sanitized, native_timeout
from pid import encode
from test_request_budget import require_native


HELLO = b'compilerwire 1\n'
LENGTH = struct.Struct('<I')
WORD = struct.Struct('<Q')


def frame(body):
    return LENGTH.pack(len(body)) + body


def magnitudes_filling(size, width):
    free = size - width * LENGTH.size
    length, extra = divmod(free, width)
    return b''.join(frame(bytes(length + (coordinate < extra) - 1) + b'\1')
                    for coordinate in range(width))


def compact(identifier, *values):
    return b'U' + WORD.pack(identifier) + compact_state(*values)


def compact_state(*values):
    return b''.join(WORD.pack(value) for value in values)


def large(identifier, *values):
    return b'L' + WORD.pack(identifier) + large_state(*values)


def large_state(*values):
    fields = [bytes((len(values),))]
    for value in values:
        magnitude = value.to_bytes((value.bit_length() + 7) // 8, 'little')
        fields.extend((LENGTH.pack(len(magnitude)), magnitude))
    return b''.join(fields)


def read_json(body):
    if body[:1] != b'J':
        raise AssertionError(f'expected JSON reply, tag was {body[:1]!r}')
    return json.loads(body[1:])


class CompilerWireClientTests(unittest.TestCase):
    def test_legacy_driver_remains_in_text_mode(self):
        from compiler import backends

        script = """
import sys
commands = [
    (b'compilerwire 1', '{"error":"unknown operation"}'),
    (b'analyze 7', '{"id":0,"width":2}'),
    (b'applyl0 0 1 2 3 4', '{"values":[0,7]}'),
    (b'applymany 0', '{"applymany":true}'),
    (b'applymany 2', None),
    (b'applyl0 0 1 2 5 6', '{"values":[0,11]}'),
    (b'applyl0 0 1 2 7 8', '{"values":[0,15]}'),
]
for request, reply in commands:
    assert sys.stdin.buffer.readline().rstrip(b'\\r\\n') == request
    if reply is not None:
        print(reply, flush=True)
assert not sys.stdin.buffer.read()
"""
        popen = subprocess.Popen

        def old_driver(_command, **kwargs):
            return popen([sys.executable, '-B', '-u', '-c', script], **kwargs)

        with (patch.object(backends.subprocess, 'Popen', side_effect=old_driver),
              GmpEvaluator('old-driver').session() as engine):
            self.assertEqual(engine.apply(7, (3, 4)), (0, 7))
            self.assertEqual(list(engine.apply_many(((7, (5, 6)), (7, (7, 8))))),
                             [(0, 11), (0, 15)])

    def test_incomplete_or_invalid_state_is_not_acknowledged(self):
        for wire in (
            b'',
            b'\x11\0',
            frame(compact(0, 7))[:-1],
            frame(b'U' + WORD.pack(0)),
            frame(b'L\x02' + LENGTH.pack(3) + b'\1'),
            frame(b'?'),
        ):
            with (self.subTest(wire=wire), BytesIO(wire) as stream,
                  self.assertRaises(WorkerExited)):
                GmpEvaluator._read_binary_state(SimpleNamespace(stdout=stream), 'applyl0', 2)

    def test_partial_reply_drops_outer_session_without_replaying(self):
        from compiler import backends

        script = """
import struct
import sys
incoming, outgoing = sys.stdin.buffer, sys.stdout.buffer
assert incoming.readline().rstrip(b'\\r\\n') == b'compilerwire 1'
outgoing.write(b'{"compilerwire":1}\\n')
outgoing.flush()
def read():
    count, = struct.unpack('<I', incoming.read(4))
    return incoming.read(count)
def send(body):
    outgoing.write(struct.pack('<I', len(body)) + body)
    outgoing.flush()
assert read() == b'Tanalyze 7'
send(b'J{"id":2,"width":2}')
assert read() == struct.pack('<BQQQ', ord('U'), 2, 3, 4)
outgoing.write(struct.pack('<I', 17) + b'U')
outgoing.flush()
"""
        popen = subprocess.Popen

        def partial_driver(_command, **kwargs):
            return popen([sys.executable, '-B', '-u', '-c', script], **kwargs)

        with (patch.object(backends.subprocess, 'Popen', side_effect=partial_driver) as started,
              GmpEvaluator('partial-driver').session() as engine):
            with self.assertRaises(WorkerExited):
                engine.apply(7, (3, 4))
            self.assertIsNone(engine._process)
            self.assertEqual(engine._analyses, {})
            started.assert_called_once()


class NativeCompilerWireTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.executable = require_native()

    def raw(self, wire, *options):
        with subprocess.Popen((self.executable, *options, '--batch'), stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            process.stdin.write(HELLO)
            process.stdin.flush()
            self.assertEqual(json.loads(process.stdout.readline()), {'compilerwire': 1})
            try:
                data, error = process.communicate(input=wire, timeout=native_timeout(20))
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise
            return data, error, process.returncode

    def exchange(self, *requests, options=()):
        data, error, status = self.raw(b''.join(map(frame, requests)), *options)
        self.assertEqual(status, 0, error)
        self.assertEqual(error, b'')
        replies = []
        while data:
            self.assertGreaterEqual(len(data), LENGTH.size)
            count, = LENGTH.unpack_from(data)
            self.assertGreaterEqual(len(data), LENGTH.size + count)
            replies.append(data[LENGTH.size:LENGTH.size + count])
            data = data[LENGTH.size + count:]
        self.assertEqual(len(replies), len(requests))
        return replies

    def test_compact_and_wide_values_in_one_session(self):
        maximum = (1 << 64) - 1
        huge = 1 << 24000
        control_bytes = 0x1a0a0d
        meta, small, wider, huge_reply, malformed, special, later = self.exchange(
            b'Tanalyze 7', compact(0, 3, 4), compact(0, maximum, 1),
            large(0, huge, 0), compact(0) + b'\0', compact(0, control_bytes, 0),
            compact(0, 9, 4))
        self.assertEqual(read_json(meta)['id'], 0)
        self.assertEqual(small, b'U' + compact_state(0, 7))
        self.assertEqual(wider, b'L' + large_state(0, 1 << 64))
        self.assertEqual(huge_reply, b'L' + large_state(0, huge))
        self.assertIn('error', read_json(malformed))
        self.assertEqual(special, b'U' + compact_state(0, control_bytes))
        self.assertEqual(later, b'U' + compact_state(0, 13))

    def test_truncated_request_cannot_publish_an_evaluation(self):
        for partial in (b'\x19\0', frame(compact(0, 3, 4))[:-1], LENGTH.pack(0xffffffff)):
            with self.subTest(partial=partial):
                data, _, status = self.raw(partial)
                self.assertNotEqual(status, 0)
                self.assertEqual(data, b'')

    def test_malformed_batch_envelope_cannot_publish_a_prefix(self):
        row = b'applyl0 0 1 2 3 4'
        for block in (b'Mapplymany invalid\n' + row,
                      b'Mapplymany 1\n' + row + b'\n' + row):
            with self.subTest(block=block):
                data, _, status = self.raw(frame(block))
                self.assertNotEqual(status, 0)
                self.assertEqual(data, b'')

    def test_invalid_binary_requests_leave_resident_handle_usable(self):
        padded = b'L' + WORD.pack(0) + bytes((2,)) + LENGTH.pack(1) + b'\0' + LENGTH.pack(0)
        meta, wrong_width, over_budget, padding, valid = self.exchange(
            b'Tanalyze 7', compact(0, 3), compact(0, 256, 1), padded, compact(0, 3, 4),
            options=('--max-bits', '8'))
        self.assertEqual(read_json(meta)['id'], 0)
        for response in (wrong_width, over_budget, padding):
            self.assertIn('error', read_json(response))
        self.assertEqual(valid, b'U' + compact_state(0, 7))

    def test_custom_quota_agrees_across_state_encodings(self):
        meta, text, small, large_reply, *failures = self.exchange(
            b'Tanalyze 7', b'Tapplyl0 0 1 2 511 0', compact(0, 511, 0), large(0, 511, 0),
            b'Tapplyl0 0 1 2 512 0', compact(0, 512, 0), large(0, 512, 0),
            options=('--max-bits', '9'))
        self.assertEqual(read_json(meta)['id'], 0)
        self.assertEqual(read_json(text), {'values': [0, 511]})
        self.assertEqual(small, b'U' + compact_state(0, 511))
        self.assertEqual(large_reply, small)
        for response in failures:
            self.assertEqual(read_json(response), {'error': 'input integer bit limit exceeded'})

    def test_custom_quota_can_exceed_the_default_in_text_and_binary(self):
        width = (1 << 20) + 1
        value = 1 << (width-1)
        text_request = f'Tapplyl0 0 1 1 {format_decimal(value)}'.encode('ascii')
        _, text, binary = self.exchange(b'Tanalyze 1', text_request, large(0, value),
                                        options=('--max-bits', str(width)))
        self.assertEqual(read_json(text), {'values': [0]})
        self.assertEqual(binary, b'U' + compact_state(0))

    def test_typed_and_text_frames_share_the_payload_boundary(self):
        limit = (4 << 20) + 1
        width = 8
        pid, _ = encode(tuple(((i,), (), ()) for i in range(width)))
        text = b'Tapplyl0 0 1 8' + b' 1' * width
        large_header = b'L' + WORD.pack(0) + bytes((width,))
        project_header = struct.pack('<BQIII', ord('P'), 0, width, 1, 0) + b'L'
        replies = self.exchange(
            f'Tanalyze {pid}'.encode(), b'Tcompilerproject 1',
            text.ljust(limit), large_header + magnitudes_filling(limit-len(large_header), width),
            project_header + magnitudes_filling(limit-len(project_header), width),
            compact(0, *range(width)), options=('--max-bits', str(1 << 23)))
        self.assertEqual(read_json(replies[0])['width'], width)
        self.assertEqual(read_json(replies[1]), {'compilerproject': 1})
        self.assertEqual(read_json(replies[2]), {'values': [0] * width})
        self.assertEqual(replies[3:], [b'U' + compact_state(*([0] * width)),
                                       b'U' + compact_state(0), b'U' + compact_state(*([0] * width))])
        data, error, status = self.raw(LENGTH.pack(limit+1))
        self.assertEqual((data, status), (b'', 1))
        self.assertIn(b'compiler request frame limit exceeded', error)

    def test_child_diagnostics_name_the_invalid_coordinate(self):
        meta, part, call, valid = self.exchange(
            b'Tanalyze 7', b'Tchild 0 3 0', b'Tchild 0 0 3', compact(0, 3, 4))
        self.assertEqual(read_json(meta)['id'], 0)
        self.assertEqual(read_json(part), {'error': 'part index outside analysis'})
        self.assertEqual(read_json(call), {'error': 'unknown direct call'})
        self.assertEqual(valid, b'U' + compact_state(0, 7))

    def test_compiler_adapter_and_stop_cross_sqlite(self):
        compact_program, _ = encode(tuple(((i,), (), ()) for i in range(8)))
        variable_program, _ = encode(tuple(((i,), (), ()) for i in range(9)))
        horizon = 1 << 96
        done = {'values': [0, 7], 'steps': 1, 'first_zero': 1, 'terminated': True}
        unchanged = {'values': [0, 7], 'steps': horizon,
                     'first_zero': None, 'terminated': False}
        initial_zero = {'values': [0, 7], 'steps': 0, 'first_zero': 0, 'terminated': True}
        expected = Pool().analyze(7).evaluate((3, 4), horizon, stop_variable=0)
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD, prefix='compiler-wire-') as folder:
            source = Path(folder) / 'python cache.sqlite'
            saved = Path(folder) / 'GMP caché.sqlite'
            pool = Pool()
            pool.analyze(7).apply((3, 4))
            pool.save(source)
            with GmpEvaluator(self.executable).session() as engine:
                process = engine._process
                self.assertTrue(process._pid_compiler_wire)

                def control(command):
                    return engine._request(process, command, command.split()[0])

                self.assertEqual(control(f'loadselectedlearned 1 7 - - - - "{source}"'), {'loaded': 1})
                self.assertEqual(engine.apply(7, (3, 4)), (0, 7))
                self.assertEqual(control('stats')['successor_computations'], 0)
                self.assertEqual(engine.apply(7, ((1 << 64) - 1, 1)), (0, 1 << 64))
                self.assertEqual(engine.apply(7, (1 << 24000, 3)), (0, (1 << 24000) + 3))
                self.assertEqual(engine.apply(compact_program, (1,) * 8), (0,) * 8)
                self.assertEqual(engine.apply(variable_program, (1,) * 9), (0,) * 9)
                self.assertEqual(control(f'evaluatel0 0 {horizon} 0 2 3 4'), done)
                self.assertEqual(control(f'evaluatel0 0 {horizon} 1 2 3 4'), unchanged)
                self.assertEqual(control(f'evaluatel0 0 {horizon} 0 2 0 7'), initial_zero)
                drain, _ = encode((((0, 1), (), (2,)), ((2,), (), (1,))))
                identifier = control(f'analyze {drain}')['id']
                future = control(f'evaluatel0 {identifier} {horizon} 0 3 {horizon + 1} 1 0')
                self.assertEqual(future, {'values': [1, 1, 0], 'steps': horizon,
                                          'first_zero': horizon + 1, 'terminated': False})
                self.assertEqual(control(f'save "{saved}"'), {'saved': True})
            self.assertEqual(Pool().load(saved, programs=[7]).analyze(7)
                             .evaluate((3, 4), horizon, stop_variable=0), expected)

    @unittest.skipUnless(os.name == 'nt' and not native_sanitized(),
                         'requires a Windows Job memory limit without ASan')
    def test_real_oom_keeps_confirmed_binary_learning(self):
        with (patch.dict(os.environ, PID_WORKER_MEMORY_MB='96'),
              GmpEvaluator(self.executable, max_bits=None, max_instructions=None).session() as engine):
            self.assertTrue(engine._process._pid_compiler_wire)
            self.assertEqual(engine.apply(7, (3, 4)), (0, 7))
            self.assertEqual(engine.apply(22512575, (5, 1, 0, 0)), (0, 32, 0, 0))
            process = engine._process
            handles = dict(engine._analyses)
            with self.assertRaises(WorkerMemoryError):
                engine.apply(22512575, (950_000_000, 1, 0, 0))
            self.assertIs(engine._process, process)
            self.assertEqual(engine._analyses, handles)
            self.assertEqual(engine.apply(7, (3, 4)), (0, 7))
            self.assertEqual(engine.apply(22512575, (5, 1, 0, 0)), (0, 32, 0, 0))
            self.assertEqual(engine._request(process, 'stats', 'stats')['successor_computations'], 0)

    def test_public_handles_survive_replacement_in_the_same_session(self):
        with (patch.dict(os.environ, PID_TEST_WORKER_REQUEST='stats',
                         PID_TEST_WORKER_BOUNDARY='before_request'),
              GmpEvaluator(self.executable).session() as engine):
            process = engine._process
            engine._request(process, 'analyze 1', 'analyze')
            analysis = engine._request(process, 'analyze 7', 'analyze')
            identifier = analysis['id']
            command = f'applyl0 {identifier} 1 2 3 4'
            self.assertEqual(engine._request(process, command, 'applyl0'), {'values': [0, 7]})
            inspect = f'analysis {identifier}'
            confirmed = engine._request(process, inspect, 'analysis')
            self.assertEqual(confirmed['id'], identifier)
            with self.assertRaises(WorkerMemoryError):
                engine._request(process, 'stats', 'stats')
            self.assertEqual(engine._request(process, inspect, 'analysis'), confirmed)
            self.assertEqual(engine._request(process, command, 'applyl0'), {'values': [0, 7]})


class CompilerBatchAttributionTests(unittest.TestCase):
    rows = ((1, 2), (3, 4), (5, 6))
    results = ((0, 3), (0, 7), (0, 11))

    def test_transport_failure_before_submission_retries_the_whole_batch(self):
        for stage in ('_supports_batch', '_prepare'):
            with self.subTest(stage=stage):
                engine = GmpEvaluator('scripted-driver')
                failure = WorkerExited('transport closed before evaluating rows')
                prepare = (failure, 0) if stage == '_prepare' else (0,)
                probe = (failure, True) if stage == '_supports_batch' else (True, True)
                with (patch.object(engine, '_supports_batch', side_effect=probe),
                      patch.object(engine, '_prepare', side_effect=prepare),
                      patch.object(engine, '_send_request') as send,
                      patch.object(engine, '_read_block', return_value=(row for row in self.results)),
                      patch.object(engine, '_transport_error', return_value=failure) as recover):
                    actual = list(engine._apply_block(7, 2, self.rows))
                self.assertEqual(actual, list(self.results))
                recover.assert_called_once_with(failure)
                send.assert_called_once_with(
                    None, 'applymany 3\napplyl0 0 1 2 1 2\napplyl0 0 1 2 3 4\napplyl0 0 1 2 5 6',
                    'applymany', block=True)

    def test_repeated_preparation_failure_is_reported_for_the_whole_batch(self):
        engine = GmpEvaluator('scripted-driver')
        failure = WorkerExited('transport closed before evaluating rows')
        with (patch.object(engine, '_supports_batch', return_value=True),
              patch.object(engine, '_prepare', side_effect=failure) as prepare,
              patch.object(engine, '_send_request') as send,
              patch.object(engine, '_transport_error', return_value=failure)):
            actual = list(engine._apply_block(7, 2, self.rows))
        self.assertEqual(len(actual), len(self.rows))
        for error in actual:
            self.assertIsInstance(error, WorkerExited)
            self.assertIn('preparar el lote', str(error))
        self.assertEqual(prepare.call_count, 2)
        send.assert_not_called()

    def test_ambiguous_transport_failure_keeps_prefix_and_never_replays(self):
        for fail_at in ('send', 'read'):
            with self.subTest(fail_at=fail_at):
                engine = GmpEvaluator('scripted-driver')
                failure = WorkerExited('transport closed after possible submission')

                def replies():
                    yield self.results[0]
                    raise failure

                with (patch.object(engine, '_supports_batch', return_value=True),
                      patch.object(engine, '_prepare', return_value=0),
                      patch.object(engine, '_send_request',
                                   side_effect=failure if fail_at == 'send' else None) as send,
                      patch.object(engine, '_read_block', return_value=replies()),
                      patch.object(engine, '_apply_value') as apply_one,
                      patch.object(engine, '_transport_error', return_value=failure) as recover):
                    actual = list(engine._apply_block(7, 2, self.rows))
                expected = [failure]*3 if fail_at == 'send' else [self.results[0], failure, failure]
                self.assertEqual(actual, expected)
                send.assert_called_once()
                apply_one.assert_not_called()
                recover.assert_called_once_with(failure)
