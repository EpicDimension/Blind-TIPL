"""Decimal fallback must preserve exact values even with the minimum CPython limit."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import contextmanager
from io import StringIO
import random
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from compiler.backends import GmpEvaluator, WorkerExited
from compiler.decimal_io import _chunk_digits, _supervised_decimal_io, format_decimal, parse_decimal


@contextmanager
def digit_limit(limit):
    old_limit = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(limit)
    try:
        yield
    finally:
        sys.set_int_max_str_digits(old_limit)


class DecimalFallback(unittest.TestCase):
    def test_chunk_size_defaults_on_early_python_310(self):
        with patch('compiler.decimal_io.sys', SimpleNamespace()):
            self.assertEqual(_chunk_digits(), 4000)

    def test_fallback_matches_builtin_for_uneven_and_zero_chunks(self):
        rng = random.Random(11)
        limits = (sys.int_info.str_digits_check_threshold, 4300) if hasattr(sys, 'get_int_max_str_digits') else (640, 4300)
        for limit in limits:
            samples = [
                '9' * (limit-1), '9' * limit, '9' * (limit+1),
                '1' + '0' * (limit*3+98), '0' * (limit+1),
                '03' + '0' * (limit*2) + '0023',
                ''.join(str(rng.randrange(10)) for _ in range(limit*2+97)),
            ]
            if hasattr(sys, 'get_int_max_str_digits'):
                with digit_limit(0):
                    expected = [(int(s), str(int(s))) for s in samples]
                with digit_limit(limit):
                    self.assert_samples(samples, expected)
                    self.assertEqual(sys.get_int_max_str_digits(), limit)
            else:
                self.assert_samples(samples, [(int(s), str(int(s))) for s in samples])

    def assert_samples(self, samples, expected):
        for text, (value, binary) in zip(samples, expected):
            self.assertEqual(parse_decimal(text), value)
            self.assertEqual(format_decimal(value), binary)

    def test_decimal_grammar_unchanged(self):
        for text in ('', '-1', '+1', '012\n', '２０２６', '1_000'):
            with self.assertRaisesRegex(ValueError, 'nonnegative decimal'):
                parse_decimal(text)
        for value in (-1, True, 0.0):
            with self.assertRaisesRegex(ValueError, 'nonnegative integer'):
                format_decimal(value)


class SupervisedDecimal(unittest.TestCase):
    def test_large_values_preserve_grammar_and_the_optional_fallback(self):
        source = '1' + '0032467890'*527
        expected = 10**(len(source)-1) + parse_decimal(source[1:])
        for available in (True, False):
            with self.subTest(gmp_available=available), patch.dict(sys.modules):
                if not available:
                    sys.modules['gmpy2'] = None
                read, write = _supervised_decimal_io()
                for text in (source, '0'*91+source):
                    self.assertEqual(read(text), expected)
                    self.assertEqual(write(expected), source)
                with self.assertRaisesRegex(ValueError, 'nonnegative decimal'):
                    read('+'+source)
                with self.assertRaisesRegex(ValueError, 'nonnegative integer'):
                    write(-expected)


class NativeReplyDecimal(unittest.TestCase):
    @staticmethod
    def _read_reply(wire):
        return GmpEvaluator._read_reply(SimpleNamespace(stdout=StringIO(wire)), 'applyl0')

    def test_regular_reply_does_not_use_decimal_fallback(self):
        with patch('compiler.backends._response_integer', side_effect=AssertionError('slow decimal parser')):
            self.assertEqual(self._read_reply('{"values":[0,18446744073709551616]}\n'),
                             {'values': [0, 1 << 64]})

    def test_exact_reply_falls_back_at_the_python_digit_limit(self):
        digits = '1' + '0'*720
        if hasattr(sys, 'set_int_max_str_digits'):
            with digit_limit(640):
                self.assertEqual(self._read_reply(f'{{"values":[{digits},-{digits}]}}\n'),
                                 {'values': [10**720, -(10**720)]})
                self.assertEqual(sys.get_int_max_str_digits(), 640)
        else:
            self.assertEqual(self._read_reply(f'{{"values":[{digits},-{digits}]}}\n'),
                             {'values': [10**720, -(10**720)]})

    def test_malformed_reply_keeps_the_transport_error(self):
        for wire in ('{"values":[1]}', '{"values":[1,]}\n', '[]\n'):
            with self.subTest(wire=wire), self.assertRaises(WorkerExited):
                self._read_reply(wire)
