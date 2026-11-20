"""The Python worker enables its sanitizer policy only for an explicit profile."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from contextlib import closing
import ctypes
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from pid_worker import PythonWorker, _own_worker_windows, _worker_memory_limit


class WorkerMemoryPolicyTests(unittest.TestCase):
    def test_windows_defaults_and_explicit_profile(self):
        mib = 1 << 20
        with patch('pid_worker.os.name', 'nt'):
            for environment, expected in (
                ({}, 1024*mib),
                ({'ASAN_OPTIONS': ''}, 1024*mib),
                ({'ASAN_OPTIONS': 'detect_leaks=0', 'PID_TEST_SANITIZED': '0'}, 1024*mib),
                ({'PID_TEST_SANITIZED': '1'}, 0),
                ({'PID_TEST_SANITIZED': '1', 'PID_WORKER_MEMORY_MB': '24'}, 24*mib),
                ({'PID_WORKER_MEMORY_MB': '0'}, 0),
            ):
                with self.subTest(environment=environment), patch('pid_worker.os.environ', environment):
                    self.assertEqual(_worker_memory_limit(), expected)

    def test_posix_keeps_optional_address_limit(self):
        with patch('pid_worker.os.name', 'posix'), patch('pid_worker.os.environ', {}):
            self.assertEqual(_worker_memory_limit(), 0)
        with patch('pid_worker.os.name', 'posix'), patch('pid_worker.os.environ', {'PID_WORKER_MEMORY_MB': '24'}):
            self.assertEqual(_worker_memory_limit(), 24 << 20)

    def test_invalid_posix_memory_limit_is_rejected_before_launch(self):
        environment = dict(os.environ, PID_WORKER_MEMORY_MB='invalid')
        system = SimpleNamespace(name='posix', environ=environment, getpid=os.getpid)
        with (closing(PythonWorker('compiler', (100, 1 << 20))) as worker,
              patch('pid_worker.os', system),
              patch('pid_worker.start_worker', side_effect=AssertionError('unexpected launch')) as launch):
            with self.assertRaisesRegex(ValueError, 'invalid PID_WORKER_MEMORY_MB'):
                worker.call('apply', 7, (2, 3))
        launch.assert_not_called()

    def test_windows_job_errors_preserve_last_error_and_close_open_handles(self):
        for operation, closed in (
            ('CreateJobObjectW', []),
            ('SetInformationJobObject', [call(10)]),
            ('OpenProcess', [call(10)]),
            ('AssignProcessToJobObject', [call(20), call(10)]),
        ):
            with self.subTest(operation=operation):
                kernel = Mock()
                kernel.CreateJobObjectW.return_value = 10
                kernel.SetInformationJobObject.return_value = 1
                kernel.OpenProcess.return_value = 20
                kernel.AssignProcessToJobObject.return_value = 1
                getattr(kernel, operation).return_value = 0
                with (patch.object(ctypes, 'WinDLL', return_value=kernel, create=True),
                      patch.object(ctypes, 'get_last_error', return_value=5, create=True),
                      patch.object(ctypes, 'WinError', return_value=OSError('access denied'),
                                   create=True) as winerror):
                    with self.assertRaisesRegex(OSError, 'access denied'):
                        _own_worker_windows(123, 0)
                winerror.assert_called_once_with(5)
                self.assertEqual(kernel.CloseHandle.call_args_list, closed)
