"""The Python worker enables its sanitizer policy only for an explicit profile."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import unittest
from unittest.mock import patch

from pid_worker import _worker_memory_limit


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
