"""Independently encode batch frames and compare native states and recovery."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import json
import os
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from d0 import Pool
from native_test_paths import BUILD, native_sanitized, native_timeout
from pid import encode
from test_compiler_wire import HELLO, LENGTH, compact_state, frame, magnitudes_filling, read_json
from test_request_budget import require_native


NEGOTIATE = b'Tcompilerbatch 1'
HELLO_BATCH = {'compilerbatch': 1}
BLOCK_BYTES = 1 << 20
BATCH_HEADER = struct.Struct('<B Q I B')


def request(identifier, width, *rows, count=None):
    return (BATCH_HEADER.pack(ord('B'), identifier, width, len(rows) if count is None else count)
            + b''.join(map(frame, rows)))


def compact_row(*values):
    return b'U'+compact_state(*values)


def magnitudes(*values):
    return b''.join(frame(value.to_bytes((value.bit_length()+7)//8, 'little')) for value in values)


def drain_program(width):
    return encode(tuple(((i,), (), (i+1,)) for i in range(width-1)))[0]


class CompilerBatchNative(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.executable = require_native()

    def raw(self, *payloads, options=()):
        with subprocess.Popen((self.executable, *options, '--batch'), stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            process.stdin.write(HELLO)
            process.stdin.flush()
            self.assertEqual(json.loads(process.stdout.readline()), {'compilerwire': 1})
            try:
                data, errors = process.communicate(b''.join(map(frame, payloads)), timeout=native_timeout(20))
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise
            status = process.returncode
        replies = []
        cursor = 0
        while cursor < len(data):
            self.assertGreaterEqual(len(data)-cursor, LENGTH.size)
            size, = LENGTH.unpack_from(data, cursor)
            cursor += LENGTH.size
            self.assertGreater(size, 0)
            self.assertGreaterEqual(len(data)-cursor, size)
            replies.append(data[cursor:cursor+size])
            cursor += size
        return status, errors, replies

    def exchange(self, *payloads, options=()):
        status, errors, replies = self.raw(NEGOTIATE, *payloads, options=options)
        self.assertEqual((status, errors), (0, b''))
        self.assertEqual(read_json(replies[0]), HELLO_BATCH)
        return replies[1:]

    def test_order_width_and_conversion_across_word_boundary(self):
        for width in (8, 9, 64):
            with self.subTest(width=width):
                pid = drain_program(width)
                zeros = (0,)*(width-1)
                maximum = (1 << 64)-1
                sample = (1 << 4096)+0x1a0d0a
                rows = (compact_row(*(zeros+(0x1a0d0a,))),
                        compact_row(*((1,)+zeros[:-1]+(maximum,))),
                        b'L'+magnitudes(*(zeros+(sample,))))
                meta, small, crossed, large, control = self.exchange(
                    f'Tanalyze {pid}'.encode(), request(0, width, *rows),
                    f'Tapplyl0 0 1 {width} {"1 "*width}'.encode())
                self.assertEqual(read_json(meta)['width'], width)
                self.assertEqual(small, compact_row(*(zeros+(0x1a0d0a,))))
                self.assertEqual(crossed, b'W'+magnitudes(*(zeros+(1 << 64,))))
                self.assertEqual(large, b'W'+magnitudes(*(zeros+(sample,))))
                self.assertEqual(read_json(control), {'values': [*zeros, width]})

    def test_compact_rows_replace_previous_values_after_interleaved_requests(self):
        width = 9
        pid = drain_program(width)
        _, _, full, bad, large, wide, zero = self.exchange(
            b'Tanalyze 7', f'Tanalyze {pid}'.encode(),
            request(0, 2, compact_row(1 << 32, 15), compact_row(9),
                    b'L' + magnitudes(0, 1 << 512)),
            request(1, width, compact_row(*range(width))),
            request(0, 2, compact_row(0, 0)))
        self.assertEqual(full, compact_row(0, (1 << 32) + 15))
        self.assertIn('width', read_json(bad)['error'])
        self.assertEqual(large, b'W' + magnitudes(0, 1 << 512))
        self.assertEqual(wide, compact_row(*(0,)*(width - 1), sum(range(width))))
        self.assertEqual(zero, compact_row(0, 0))

    def test_row_errors_keep_subsequent_rows_and_session_usable(self):
        rows = (compact_row(3, 4), compact_row(3), b'?',
                b'L'+frame(b'\x01\0')+frame(b''), compact_row(256, 0), compact_row(5, 6))
        meta, first, width, tag, invalid, quota, last, control = self.exchange(
            b'Tanalyze 7', request(0, 2, *rows), b'Tapplyl0 0 1 2 7 8', options=('--max-bits', '8'))
        self.assertEqual(read_json(meta)['id'], 0)
        self.assertEqual(first, compact_row(0, 7))
        self.assertIn('width', read_json(width)['error'])
        self.assertIn('apply request', read_json(tag)['error'])
        self.assertIn('magnitude', read_json(invalid)['error'])
        self.assertEqual(read_json(quota), {'error': 'input integer bit limit exceeded'})
        self.assertEqual(last, compact_row(0, 11))
        self.assertEqual(read_json(control), {'values': [0, 15]})

    def test_binary_block_keeps_its_own_envelope_limit(self):
        width = 2
        pid, _ = encode(tuple(((i,), (), ()) for i in range(width)))
        metadata = f'Tanalyze {pid}'.encode()
        overhead = BATCH_HEADER.size + LENGTH.size + 1
        row = b'L' + magnitudes_filling(BLOCK_BYTES-overhead, width)
        options = ('--max-bits', str(1 << 23))
        self.assertEqual(self.exchange(metadata, request(0, width, row), options=options)[1],
                         compact_row(0, 0))
        status, error, replies = self.raw(NEGOTIATE, metadata, request(0, width, row+b'\1'),
                                          options=options)
        self.assertEqual((status, len(replies)), (1, 2))
        self.assertIn(b'compiler binary block byte limit exceeded', error)

    def test_invalid_envelope_cannot_publish_any_rows(self):
        row = compact_row(3, 4)
        malformed = (request(0, 2, row, count=2), request(0, 2, row, row, count=1),
                     request(0, 2, row)[:-1], request(0, 2, count=33), request(0, 2, count=0),
                     request(0, (1 << 18)+1, row))
        for payload in malformed:
            with self.subTest(payload=payload):
                status, _, replies = self.raw(NEGOTIATE, b'Tanalyze 7', payload)
                self.assertNotEqual(status, 0)
                self.assertEqual(len(replies), 2)
                self.assertEqual(read_json(replies[0]), HELLO_BATCH)
                self.assertEqual(read_json(replies[1])['id'], 0)

    def test_worker_start_failure_is_reported_before_submission_in_both_modes(self):
        body = request(0, 2, compact_row(3, 4), compact_row(5, 6))
        command = b'Mapplymany 2\napplyl0 0 1 2 3 4\napplyl0 0 1 2 5 6'
        with patch.dict(os.environ, PID_WORKER_MEMORY_MB='invalid'):
            replies = self.exchange(body, command)
        error = {'error': 'cannot prepare GMP batch: invalid PID_WORKER_MEMORY_MB'}
        self.assertEqual([read_json(reply) for reply in replies], [error]*4)

    def test_overlong_text_is_consumed_through_newline_or_eof(self):
        body = b'x'*((4 << 20)+1)
        for tail, expected in ((b'', 1), (b'\nanalyze 7\n', 2)):
            with self.subTest(terminated=bool(tail)):
                run = subprocess.run((self.executable, '--batch'), input=body+tail,
                                     capture_output=True, timeout=native_timeout(10))
                self.assertEqual((run.returncode, run.stderr), (0, b''))
                replies = list(map(json.loads, run.stdout.splitlines()))
                self.assertEqual(len(replies), expected)
                self.assertEqual(replies[0], {'error': 'request byte limit exceeded'})
                if tail:
                    self.assertEqual(replies[1]['width'], 2)

    def test_frame_limit_counts_actual_binary_bytes(self):
        overhead = len(request(0, 1, b'L'+frame(b'')))
        magnitude = b'\x01'*(BLOCK_BYTES-overhead)
        full = request(0, 1, b'L'+frame(magnitude))
        self.assertEqual(len(full), BLOCK_BYTES)
        meta, state = self.exchange(b'Tanalyze 1', full, options=('--unbounded',))
        self.assertEqual(read_json(meta)['width'], 1)
        self.assertEqual(state, compact_row(0))
        status, errors, replies = self.raw(NEGOTIATE, full+b'\0', options=('--unbounded',))
        self.assertNotEqual(status, 0)
        self.assertIn(b'compiler binary block byte limit exceeded', errors)
        self.assertEqual([read_json(reply) for reply in replies], [HELLO_BATCH])

    def test_partial_response_restarts_only_a_lost_row_and_suffix(self):
        for boundary in ('before_request', 'after_checkpoint', 'partial_response'):
            with (self.subTest(boundary=boundary),
                  patch.dict(os.environ, PID_TEST_WORKER_REQUEST='applyl0 0 1 2 9 1',
                             PID_TEST_WORKER_BOUNDARY=boundary)):
                _, accepted, failed, later, control = self.exchange(
                    b'Tanalyze 7', request(0, 2, compact_row(3, 4), compact_row(9, 1), compact_row(5, 6)),
                    f'Tevaluatel0 0 {1 << 96} 0 2 3 4'.encode())
                self.assertEqual(accepted, compact_row(0, 7))
                self.assertEqual(read_json(failed), {'error': 'GMP worker ran out of memory'})
                self.assertEqual(later, compact_row(0, 11))
                self.assertEqual(read_json(control), {'values': [0, 7], 'steps': 1,
                                                      'first_zero': 1, 'terminated': True})

    def test_batch_keeps_python_and_gmp_sqlite_interoperable(self):
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD, prefix='compiler-batch-') as folder:
            source, target = Path(folder)/'Python.sqlite', Path(folder)/'GMP.sqlite'
            pool = Pool()
            original = pool.analyze(7).evaluate((3, 4), 1 << 96, stop_variable=0)
            pool.save(source)
            loaded, meta, first, second, stopped, stat, saved = self.exchange(
                f'Tloadselectedlearned 1 7 - - - - "{source}"'.encode('utf-8'), b'Tanalyze 7',
                request(0, 2, compact_row(3, 4), compact_row(5, 6)),
                f'Tevaluatel0 0 {1 << 96} 0 2 3 4'.encode(), b'Tstats',
                f'Tsave "{target}"'.encode('utf-8'))
            self.assertEqual(read_json(loaded), {'loaded': 1})
            self.assertEqual(read_json(meta)['id'], 0)
            self.assertEqual((first, second), (compact_row(0, 7), compact_row(0, 11)))
            self.assertEqual(read_json(stopped), {'values': [0, 7], 'steps': 1,
                                                  'first_zero': 1, 'terminated': True})
            self.assertEqual(read_json(stat)['successor_computations'], 0)
            self.assertEqual(read_json(saved), {'saved': True})
            reloaded = Pool().load(target, programs=[7]).analyze(7)
            self.assertEqual(reloaded.evaluate((3, 4), 1 << 96, stop_variable=0), original)

    @unittest.skipUnless(os.name == 'nt' and not native_sanitized(),
                         'requires a Windows Job memory limit without ASan')
    def test_real_oom_keeps_the_batch_prefix_and_analysis_handle(self):
        with patch.dict(os.environ, PID_WORKER_MEMORY_MB='96'):
            learned, prepared, first, failed, later, reused_root, reused_explosive, stopped, stat = self.exchange(
                b'Tanalyze 7', b'Tanalyze 22512575',
                request(1, 4, compact_row(5, 1, 0, 0), compact_row(950_000_000, 1, 0, 0),
                        compact_row(7, 1, 0, 0)),
                b'Tanalyze 7', b'Tanalyze 22512575',
                f'Tevaluatel0 0 {1 << 96} 0 2 3 4'.encode(), b'Tstats', options=('--unbounded',))
            self.assertEqual(read_json(learned)['id'], 0)
            self.assertEqual(read_json(prepared)['id'], 1)
            self.assertEqual(first, compact_row(0, 32, 0, 0))
            self.assertEqual(read_json(failed), {'error': 'GMP worker ran out of memory'})
            self.assertEqual(later, compact_row(0, 128, 0, 0))
            self.assertEqual(read_json(reused_root)['id'], 0)
            self.assertEqual(read_json(reused_explosive)['id'], 1)
            self.assertEqual(read_json(stopped)['first_zero'], 1)
            self.assertEqual(read_json(stat)['analyses'], 0)
            self.assertGreaterEqual(read_json(stat)['analysis_hits'], 2)
