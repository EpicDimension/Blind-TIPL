"""Executable resolution and the suite's external-build entry point."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import check_suite
import native_test_paths
from native_test_paths import native_executable


SUFFIX = '.exe' if os.name == 'nt' else ''


class NativePathTests(unittest.TestCase):
    def test_explicit_overrides_precede_the_configured_directory(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, clear=True):
            folder = Path(folder)
            direct = folder / 'primary'
            legacy = folder / 'legacy'
            direct.touch()
            legacy.touch()
            os.environ.update(PID_TEST_NATIVE_DIR=str(folder), PID_ENGINE=str(direct),
                              PID_OLD_ENGINE=str(legacy))
            options = dict(variable='PID_ENGINE', legacy_variable='PID_OLD_ENGINE',
                           require_override=True)
            # Windows TEMP can use a short name while the driver paths are canonical.
            self.assertEqual(native_executable('d0', **options), direct.resolve())
            del os.environ['PID_ENGINE']
            self.assertEqual(native_executable('d0', **options), legacy.resolve())
            legacy.unlink()
            with self.assertRaisesRegex(FileNotFoundError, 'PID_OLD_ENGINE'):
                native_executable('d0', **options)
            del os.environ['PID_OLD_ENGINE']
            self.assertEqual(native_executable('d0', **options), folder.resolve() / ('d0' + SUFFIX))

    def test_local_legacy_fallback_does_not_leak_into_an_external_build(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, clear=True):
            folder = Path(folder)
            primary = folder / ('current' + SUFFIX)
            legacy = folder / ('old' + SUFFIX)
            with patch.object(native_test_paths, 'BUILD', folder):
                legacy.touch()
                self.assertEqual(native_executable('current', legacy='old'), legacy)
                primary.touch()
                self.assertEqual(native_executable('current', legacy='old'), primary)
                external = folder / 'other'
                os.environ['PID_TEST_NATIVE_DIR'] = str(external)
                self.assertEqual(native_executable('current', legacy='old'),
                                 external.resolve() / primary.name)

    def test_suite_creates_local_build_when_using_external_drivers(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, clear=True):
            folder = Path(folder)
            external = folder / 'external'
            external.mkdir()
            for name in {*check_suite.DRIVERS.values(), *check_suite.DISCOVERED_DRIVERS,
                         *(row[0] for row in check_suite.SELF_TESTS), 'test_sqlite_profile',
                         'test_console_terminal_native'}:
                (external / (name + SUFFIX)).touch()
            build = folder / 'checkout' / 'build'
            tests = folder / 'suite'
            tests.mkdir()
            for name in ('test_z.py', 'helper.py', 'test_a.py'):
                (tests / name).touch()
            (tests / 'test_directory.py').mkdir()
            probe = SimpleNamespace(stdout='test SQLite')
            result = check_suite.SuiteResult(StringIO(), True, 2)
            result.testsRun = 1
            with (
                patch.object(check_suite, 'BUILD', build),
                patch.object(check_suite, 'UTESTS', tests),
                patch.object(check_suite.os, 'chdir'),
                patch('sys.argv', ['check_suite.py', '--native-dir', str(external)]),
                patch('d0_sqlite.SqliteWindow.wal_full_available', return_value=False),
                patch.object(check_suite.subprocess, 'run', return_value=probe),
                patch.object(check_suite.unittest.defaultTestLoader, 'loadTestsFromNames',
                             return_value=unittest.TestSuite()) as loader,
                patch.object(check_suite.unittest.TextTestRunner, 'run', return_value=result),
                redirect_stdout(StringIO()),
            ):
                self.assertEqual(check_suite.main(), 0)
            self.assertEqual(tuple(loader.call_args.args[0]), ('test_a', 'test_z'))
            self.assertTrue(build.is_dir())
            self.assertEqual(list(build.iterdir()), [])
            self.assertEqual(Path(os.environ['D0_CPP_EXE']), external.resolve() / ('d0' + SUFFIX))


if __name__ == '__main__':
    unittest.main()
