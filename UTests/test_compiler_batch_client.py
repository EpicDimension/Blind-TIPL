"""Check the Python GMP client against an independent compiler batch peer."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import closing, contextmanager
from io import BytesIO
import struct
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from compiler.backends import EvaluationError, GmpEvaluator, WorkerExited, WorkerMemoryError


PEER = r'''
import struct
import sys

source, output = sys.stdin.buffer, sys.stdout.buffer
assert source.readline().rstrip(b'\r\n') == b'compilerwire 1'
output.write(b'{"compilerwire":1}\n')
output.flush()

def read():
    size, = struct.unpack('<I', source.read(4))
    payload = source.read(size)
    assert len(payload) == size
    return payload

def send(body):
    output.write(struct.pack('<I', len(body)) + body)
    output.flush()

def compact(*values):
    return b'U' + struct.pack('<' + 'Q' * len(values), *values)

def magnitudes(*values):
    fields = []
    for value in values:
        raw = value.to_bytes((value.bit_length() + 7) // 8, 'little')
        fields.extend((struct.pack('<I', len(raw)), raw))
    return b''.join(fields)

def take_magnitudes(fields, width):
    result = []
    for _ in range(width):
        count, = struct.unpack_from('<I', fields)
        raw = fields[4:4 + count]
        assert len(raw) == count and (not raw or raw[-1])
        result.append(int.from_bytes(raw, 'little'))
        fields = fields[4 + count:]
    assert not fields
    return tuple(result)

def block(body, identifier, width):
    tag, handle, observed_width, count = struct.unpack_from('<cQIB', body)
    assert (tag, handle, observed_width) == (b'B', identifier, width)
    assert 0 < count <= 32 and len(body) <= 1 << 20
    cursor = struct.calcsize('<cQIB')
    rows = []
    for _ in range(count):
        size, tag = struct.unpack_from('<Ic', body, cursor)
        fields = body[cursor + 5:cursor + 4 + size]
        if tag == b'U':
            values = struct.unpack('<' + 'Q' * width, fields)
        else:
            assert tag == b'L'
            values = take_magnitudes(fields, width)
        rows.append((tag, values))
        cursor += 4 + size
    assert cursor == len(body)
    return rows

def negotiate():
    assert read() == b'Tcompilerbatch 1'
    send(b'J{"compilerbatch":1}')
'''


@contextmanager
def peer(script, *, unbounded=False, timeout=None):
    popen = subprocess.Popen

    def replace_command(_argv, **kwargs):
        return popen((sys.executable, '-B', '-u', '-c', PEER + script), **kwargs)

    limits = {'max_bits': None, 'max_instructions': None} if unbounded else {}
    with patch('compiler.backends.subprocess.Popen', side_effect=replace_command) as started:
        with GmpEvaluator('scripted-peer', timeout=timeout, **limits).session() as engine:
            yield engine, started


class CompilerBatchClientTests(unittest.TestCase):
    def test_optional_timeout_keeps_the_confirmed_prefix_without_replay(self):
        script = r'''
from time import sleep
negotiate()
assert read() == b'Tanalyze 7'
send(b'J{"id":2,"width":2}')
assert block(read(), 2, 2) == [(b'U', (1, 2)), (b'U', (3, 4)), (b'U', (5, 6))]
send(compact(0, 3))
output.write(struct.pack('<I', 17) + b'U')
output.flush()
sleep(30)
'''
        with peer(script, timeout=1) as (engine, started):
            first, *lost = engine.apply_many((7, row) for row in ((1, 2), (3, 4), (5, 6)))
            self.assertEqual(first, (0, 3))
            self.assertEqual(len(lost), 2)
            for error in lost:
                self.assertIsInstance(error, WorkerExited)
                self.assertIn('plazo de comunicación', str(error))
            self.assertIsNone(engine._process)
            started.assert_called_once()

    def test_lazy_handshake_with_compact_and_arbitrary_width_rows(self):
        script = r'''
assert read() == b'Tanalyze 7'
send(b'J{"id":2,"width":2}')
assert read() == compact(2, 3, 4)
send(compact(0, 7))
negotiate()
assert read() == b'Tanalyze 15'
send(b'J{"id":1,"width":10}')
small = tuple(range(10))
large = (1 << 129,) + small[1:]
assert block(read(), 1, 10) == [(b'U', small), (b'L', large), (b'U', small), (b'U', small)]
send(compact(*small))
send(b'W' + magnitudes(*large))
send(b'J{"error":"GMP worker ran out of memory"}')
send(compact(*small))
assert block(read(), 2, 2) == [(b'U', (5, 6)), (b'U', (7, 8))]
send(compact(0, 11))
send(compact(0, 15))
assert not source.read()
'''
        small = tuple(range(10))
        large = (1 << 129, *small[1:])
        with peer(script) as (engine, started):
            self.assertEqual(engine.apply(7, (3, 4)), (0, 7))
            results = list(engine.apply_many((15, values) for values in (small, large, small, small)))
            self.assertEqual(results[:2], [small, large])
            self.assertIsInstance(results[2], WorkerMemoryError)
            self.assertEqual(results[3], small)
            self.assertEqual(list(engine.apply_many(((7, (5, 6)), (7, (7, 8))))), [(0, 11), (0, 15)])
        started.assert_called_once()

    def test_old_framed_peer_falls_back_to_text_once(self):
        script = r'''
assert read() == b'Tcompilerbatch 1'
send(b'J{"error":"unknown operation"}')
assert read() == b'Tanalyze 7'
send(b'J{"id":4,"width":2}')
for _ in range(2):
    assert read() == b'Mapplymany 2\napplyl0 4 1 2 1 2\napplyl0 4 1 2 3 4'
    send(b'J{"values":[0,3]}')
    send(b'J{"values":[0,7]}')
assert not source.read()
'''
        with peer(script) as (engine, started):
            for _ in range(2):
                self.assertEqual(list(engine.apply_many(((7, (1, 2)), (7, (3, 4))))), [(0, 3), (0, 7)])
        started.assert_called_once()

    def test_no_probe_for_a_single_row(self):
        script = r'''
assert read() == b'Tanalyze 7'
send(b'J{"id":0,"width":2}')
assert read() == compact(0, 1, 2)
send(compact(0, 3))
assert not source.read()
'''
        with peer(script) as (engine, _):
            self.assertEqual(list(engine.apply_many(((7, (1, 2)),))), [(0, 3)])

    def test_wide_scalar_reuses_one_probe_and_preserves_its_result_budget(self):
        script = r'''
assert read() == b'Tanalyze 15'
send(b'J{"id":9,"width":10}')
negotiate()
small = (0, 1, 2, 3, 4, 5, 6, 7, 8, 9)
large = (1 << 100, *small[1:])
assert block(read(), 9, 10) == [(b'U', small)]
send(compact(*small))
assert block(read(), 9, 10) == [(b'L', large)]
send(b'W' + magnitudes(*large))
assert block(read(), 9, 10) == [(b'U', small)]
send(b'W' + magnitudes(1 << 120, *small[1:]))
assert not source.read()
'''
        small = tuple(range(10))
        large = (1 << 100, *small[1:])
        with peer(script) as (engine, opened):
            engine.max_bits = 120
            self.assertEqual(engine.apply(15, small), small)
            self.assertEqual(engine.apply(15, large), large)
            with self.assertRaisesRegex(EvaluationError, 'resultado supera el presupuesto'):
                engine.apply(15, small)
            self.assertIs(engine._binary_batch, True)
        opened.assert_called_once()

    def test_old_wide_scalar_falls_back_to_text_once(self):
        script = r'''
assert read() == b'Tanalyze 15'
send(b'J{"id":4,"width":9}')
assert read() == b'Tcompilerbatch 1'
send(b'J{"error":"unknown operation"}')
for _ in range(2):
    assert read() == b'Tapplyl0 4 1 9 1 2 3 4 5 6 7 8 9'
    send(b'J{"values":[1,2,3,4,5,6,7,8,9]}')
assert not source.read()
'''
        values = tuple(range(1, 10))
        with peer(script) as (engine, opened):
            for _ in range(2):
                self.assertEqual(engine.apply(15, values), values)
            self.assertIs(engine._binary_batch, False)
        opened.assert_called_once()

    def test_oversized_wide_scalar_stays_on_text_path(self):
        values = (1 << 200, *range(9))
        script = f'''
assert read() == b'Tanalyze 15'
send(b'J{{"id":4,"width":10}}')
assert read() == b'Tapplyl0 4 1 10 {" ".join(map(str, values))}'
send(b'J{{"values":{list(values)}}}')
assert not source.read()
'''
        with patch('pid_worker.BLOCK_BYTES', 64), peer(script) as (engine, _):
            self.assertEqual(engine.apply(15, values), values)
            self.assertIsNone(engine._binary_batch)

    def test_ambiguous_wide_scalar_write_is_never_replayed(self):
        script = r'''
assert read() == b'Tanalyze 15'
send(b'J{"id":4,"width":10}')
negotiate()
assert block(read(), 4, 10) == [(b'U', tuple(range(10)))]
'''
        write = GmpEvaluator._write_packet
        writes = []

        def broken_flush(stream, packet):
            writes.append(packet[4])
            write(stream, packet)
            if packet[4] == ord('B'):
                raise BrokenPipeError('flush unconfirmed')

        with (peer(script) as (engine, opened),
              patch.object(GmpEvaluator, '_write_packet', staticmethod(broken_flush))):
            with self.assertRaises(WorkerExited):
                engine.apply(15, tuple(range(10)))
            self.assertIsNone(engine._process)
            self.assertEqual(writes, [ord('T'), ord('T'), ord('B')])
        opened.assert_called_once()

    def test_measures_the_binary_body_and_uses_individual_fallback(self):
        script = r'''
negotiate()
assert read() == b'Tanalyze 7'
send(b'J{"id":0,"width":2}')
half = 1 << (8 * (((1 << 20) - 40) // 2 - 1))
body = read()
assert len(body) == 1 << 20
assert block(body, 0, 2) == [(b'L', (half, 0)), (b'L', (half, 0))]
send(compact(0, 1))
send(compact(0, 2))
assert block(read(), 0, 2) == [(b'L', (half, 0))]
send(compact(0, 3))
assert block(read(), 0, 2) == [(b'L', (half << 8, 0))]
send(compact(0, 4))
oversize = 1 << (8 * (1 << 20))
assert read() == b'L' + struct.pack('<QB', 0, 2) + magnitudes(oversize, 0)
send(compact(0, 5))
assert block(read(), 0, 2) == [(b'U', (17, 0))]
send(compact(0, 6))
assert not source.read()
'''
        half = 1 << (8*((1 << 20)-40)//2-8)
        oversize = 1 << (8*(1 << 20))
        with peer(script, unbounded=True) as (engine, _):
            self.assertEqual(list(engine.apply_many(((7, (half, 0)), (7, (half, 0))))), [(0, 1), (0, 2)])
            self.assertEqual(list(engine.apply_many(((7, (half, 0)), (7, (half << 8, 0))))), [(0, 3), (0, 4)])
            self.assertEqual(list(engine.apply_many(((7, (oversize, 0)), (7, (17, 0))))), [(0, 5), (0, 6)])

    def test_block_count_and_order_across_a_cut(self):
        script = r'''
negotiate()
assert read() == b'Tanalyze 7'
send(b'J{"id":0,"width":2}')
for start, stop in ((0, 32), (32, 64), (64, 65)):
    assert block(read(), 0, 2) == [(b'U', (i, 1)) for i in range(start, stop)]
    for i in range(start, stop):
        send(compact(0, i + 1))
assert not source.read()
'''
        with peer(script) as (engine, _):
            self.assertEqual(list(engine.apply_many((7, (i, 1)) for i in range(65))),
                             [(0, i + 1) for i in range(65)])

    def test_oversized_individual_frame_reports_only_its_row(self):
        script = r'''
assert read() == b'Tanalyze 7'
send(b'J{"id":0,"width":2}')
negotiate()
assert block(read(), 0, 2) == [(b'U', (1, 2))]
send(compact(0, 3))
assert not source.read()
'''
        with (patch('pid_worker.BLOCK_BYTES', 60), patch('compiler.backends._WIRE_MAX_BYTES', 80),
              peer(script, unbounded=True) as (engine, _)):
            error, result = engine.apply_many(((7, (1 << 1600, 0)), (7, (1, 2))))
            self.assertIsInstance(error, EvaluationError)
            self.assertIn('límite de transporte', str(error))
            self.assertEqual(result, (0, 3))

    def test_early_close_drains_all_response_kinds(self):
        script = r'''
negotiate()
assert read() == b'Tanalyze 7'
send(b'J{"id":12,"width":2}')
assert block(read(), 12, 2) == [(b'U', (1, i)) for i in range(3)]
send(compact(0, 1))
send(b'J{"error":"row budget"}')
send(b'W' + magnitudes(0, 1 << 80))
assert read() == compact(12, 3, 4)
send(compact(0, 7))
assert not source.read()
'''
        with peer(script) as (engine, _):
            with closing(engine.apply_many((7, (1, i)) for i in range(3))) as results:
                self.assertEqual(next(results), (0, 1))
            self.assertEqual(engine.apply(7, (3, 4)), (0, 7))

    def test_fatal_recovery_reply_discards_unconfirmed_batch_suffix(self):
        script = r'''
negotiate()
assert read() == b'Tanalyze 7'
send(b'J{"id":0,"width":2}')
assert block(read(), 0, 2) == [(b'U', (1, i)) for i in range(3)]
send(compact(0, 1))
send(b'J{"error":"recovery storage exhausted","error_kind":"recovery_journal_full"}')
'''
        with peer(script) as (engine, started):
            first, *lost = engine.apply_many((7, (1, i)) for i in range(3))
            self.assertEqual(first, (0, 1))
            self.assertEqual(len(lost), 2)
            for error in lost:
                self.assertIsInstance(error, WorkerExited)
                self.assertIn("recovery storage exhausted", str(error))
            self.assertIsNone(engine._process)
            started.assert_called_once()

    def test_early_close_retires_a_peer_reporting_a_fatal_recovery_limit(self):
        script = r'''
negotiate()
assert read() == b'Tanalyze 7'
send(b'J{"id":0,"width":2}')
assert block(read(), 0, 2) == [(b'U', (1, 0)), (b'U', (1, 1))]
send(compact(0, 1))
send(b'J{"error":"GMP recovery identifier limit exceeded"}')
'''
        with peer(script) as (engine, started):
            with closing(engine.apply_many(((7, (1, 0)), (7, (1, 1))))) as results:
                self.assertEqual(next(results), (0, 1))
            self.assertIsNone(engine._process)
            started.assert_called_once()

    def test_legacy_text_recovery_errors_are_fatal(self):
        for operation, reply in (
                ("load", '{"error":"GMP recovery journal is full"}'),
                ("load", '{"error":"limit was reached","error_kind":"recovery_identifier_limit"}'),
                ("applymany", '{"error":"cannot prepare GMP batch: GMP recovery identifier limit exceeded"}'),
                ("servicecheckpoint", '{"error":"GMP recovery journal is full; the SQLite save may have committed"}')):
            with self.subTest(operation=operation), self.assertRaises(WorkerExited):
                GmpEvaluator._decode_reply(reply, operation)

    def test_ambiguous_submission_preserves_prefix_without_replay(self):
        script = r'''
negotiate()
assert read() == b'Tanalyze 7'
send(b'J{"id":0,"width":2}')
assert block(read(), 0, 2) == [(b'U', (1, i)) for i in range(3)]
send(compact(0, 1))
output.write(struct.pack('<I', 17) + b'U')
output.flush()
'''
        with peer(script) as (engine, started):
            results = list(engine.apply_many((7, (1, i)) for i in range(3)))
            self.assertEqual(results[0], (0, 1))
            self.assertEqual(len(results), 3)
            for result in results[1:]:
                self.assertIsInstance(result, WorkerExited)
            self.assertIsNone(engine._process)
        started.assert_called_once()

    def test_a_later_unsent_frame_uses_the_new_handle_after_outer_disconnect(self):
        scripts = iter((r'''
negotiate()
assert read() == b'Tanalyze 7'
send(b'J{"id":1,"width":2}')
assert block(read(), 1, 2) == [(b'U', (1, i)) for i in (0, 1)]
send(compact(0, 1))
''', r'''
negotiate()
assert read() == b'Tanalyze 7'
send(b'J{"id":123,"width":2}')
assert block(read(), 123, 2) == [(b'U', (1, 2))]
send(compact(0, 3))
assert not source.read()
'''))
        popen = subprocess.Popen

        def replace_command(_argv, **kwargs):
            return popen((sys.executable, '-B', '-u', '-c', PEER + next(scripts)), **kwargs)

        with (patch('pid_worker.BLOCK_ROWS', 2),
              patch('compiler.backends.subprocess.Popen', side_effect=replace_command) as started,
              GmpEvaluator('scripted-peer').session() as engine):
            first, middle, last = engine.apply_many((7, (1, i)) for i in range(3))
            self.assertEqual((first, last), ((0, 1), (0, 3)))
            self.assertIsInstance(middle, WorkerExited)
        self.assertEqual(started.call_count, 2)

    def test_invalid_binary_response_loses_the_connection(self):
        for body in (b'?', b'U', b'W\0\0\0', b'W\1\0\0\0\0', b'J{"values":[1]}'):
            with self.subTest(body=body):
                process = SimpleNamespace(stdout=BytesIO(struct.pack('<I', len(body)) + body))
                with self.assertRaises(WorkerExited):
                    GmpEvaluator._read_binary_batch_state(process, 1)
        body = b'J{"error":"bad row"}'
        process = SimpleNamespace(stdout=BytesIO(struct.pack('<I', len(body)) + body))
        with self.assertRaisesRegex(EvaluationError, 'bad row'):
            GmpEvaluator._read_binary_batch_state(process, 1)


if __name__ == '__main__':
    unittest.main()
