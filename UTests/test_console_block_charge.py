"""Console read-ahead with the real worker frame size check."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import redirect_stdout
from io import StringIO
import marshal
import unittest
from unittest.mock import patch

from console import _BatchOutput, _ManagedSession, _Selected, _run_session_loop
from pid_worker import BLOCK_BYTES, BLOCK_ROWS, _block_payload


class _Capture(_ManagedSession):
    def __init__(self, pid):
        self.pid = pid
        self.batch = True
        self.interrupted = False
        self.batches = []
        self.frames = []

    def select(self, _pid):
        return _Selected(self.pid, 2)

    def selected_bytes(self):
        return 0

    def select_time(self, _elapsed):
        return 0

    def evaluate(self, _analysis, line, _output, echo):
        echo()
        self.batches.append((line,))

    def evaluate_many(self, rows, _prompt, _output):
        self.batches.append(tuple(line for _, line in rows))
        requests = tuple((self.pid, line) for _, line in rows)
        payload, count = _block_payload('evaluate', requests)
        self.frames.append((count, len(payload), marshal.loads(payload)))

    def leave(self, *, final=False):
        pass


class ConsoleBlockCharge(unittest.TestCase):
    def capture(self, pid, lines):
        source = StringIO('7\n' + '\n'.join(lines))
        captured = _Capture(pid)
        with redirect_stdout(StringIO()):
            self.assertEqual(_run_session_loop(captured, None, source, True, _BatchOutput()), 0)
        return captured

    def test_whole_block_fits_for_large_pid_and_long_ascii_rows(self):
        for bits, chars in ((3, 12000), (128, 12000), (32768, 12000),
                            (600001, 256), (6291457, 32)):
            with self.subTest(bits=bits, chars=chars):
                pid = (1 << (bits-1)) | 1
                lines = tuple(f'{value:0{chars}d}' for value in range(1, BLOCK_ROWS+1))
                captured = self.capture(pid, lines)
                self.assertEqual([len(batch) for batch in captured.batches], [BLOCK_ROWS])
                self.assertTrue(captured.batches[0] == lines)
                (count, size, payload), = captured.frames
                self.assertEqual(count, BLOCK_ROWS)
                self.assertLessEqual(size, BLOCK_BYTES)
                action, (operation, requests) = payload
                self.assertEqual((action, operation), ('block', 'evaluate'))
                self.assertTrue(tuple(line for _, line in requests) == lines)
                self.assertTrue(all(root is requests[0][0] for root, _ in requests))
                self.assertTrue(requests[0][0] == pid)

    def test_unicode_and_range_boundaries_keep_input_order(self):
        ascii_pair = ('1', '2')
        unicode_pair = ('éαᚠ', '🦋')
        astral = '😀' * 40
        range_input = '(1-2) 4'
        lines = (*ascii_pair, astral, *unicode_pair, range_input, '9 10')
        with patch('pid_worker.BLOCK_BYTES', 100):
            captured = self.capture(7, lines)
        self.assertEqual(captured.batches,
                         [ascii_pair, (astral,), unicode_pair, (range_input,), ('9 10',)])
        self.assertEqual([frame[0] for frame in captured.frames], [2, 2])
        self.assertTrue(all(frame[1] <= 100 for frame in captured.frames))


if __name__ == '__main__':
    unittest.main()
