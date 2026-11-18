"""Protect the text parser's whitespace, quoted paths and ordered rejection."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from native_test_paths import BUILD, native_timeout
from test_request_budget import require_native


class TechnicalTextGrammar(unittest.TestCase):
    def batch(self, executable, folder, rows):
        result = subprocess.run((executable, '--batch'), cwd=folder,
                                input=('\n'.join(rows)+'\n').encode('utf-8'),
                                capture_output=True, timeout=native_timeout(15))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b'')
        return list(map(json.loads, result.stdout.splitlines()))

    def test_quoted_paths_and_exact_errors_survive_text_fallback(self):
        executable = require_native()
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD, prefix='text-grammar-') as folder:
            (Path(folder)/'quoted path').mkdir()
            path = '"quoted path/uno dos á.sqlite"'
            stop = f'evaluatel0 0 {1 << 96} 0 2 3 4'
            rows = ('\v\fanalyze\t7\r', 'applyl0 +0 0001\v2\f3 4', 'applyl0 0 1 2 3',
                    'applyl0 0 1 2 3 4 extra', f'\t save\v{path}  \r',
                    'load "unterminated', 'load', stop)
            prepared, state, missing, extra, saved, quote, path_error, stopped = self.batch(
                executable, folder, rows)
            loaded, reanalyzed, reopened = self.batch(
                executable, folder, (f'loadselectedlearned 1 7 - - - - {path}', 'analyze 7', stop))
            one_command = subprocess.run(
                (executable, 'loadselectedlearned', '1', '7', '-', '-', '-', '-',
                 f'{path}\nignored argument suffix'),
                cwd=folder, capture_output=True, timeout=native_timeout(15))
        self.assertEqual(prepared['id'], 0)
        self.assertEqual(state, {'values': [0, 7]})
        self.assertEqual(missing, {'error': 'missing argument'})
        self.assertEqual(extra, {'error': 'extra argument'})
        self.assertEqual(saved, {'saved': True})
        self.assertEqual(loaded, {'loaded': 1})
        self.assertEqual(reanalyzed['id'], 0)
        self.assertEqual(quote, {'error': 'invalid quoted database path'})
        self.assertEqual(path_error, {'error': 'missing database path'})
        self.assertEqual(stopped, {'values': [0, 7], 'steps': 1, 'terminated': True, 'first_zero': 1})
        self.assertEqual(reopened, stopped)
        self.assertEqual(one_command.returncode, 0, one_command.stderr)
        self.assertEqual(one_command.stderr, b'')
        self.assertEqual(json.loads(one_command.stdout), {'loaded': 1})
