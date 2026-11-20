"""Process ownership, diagnostics and profile policy for the validation runner."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import check_suite
from native_test_paths import native_timeout


class RunnerTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.folder = Path(stack.enter_context(TemporaryDirectory()))
        environment = {'PYTHONPATH': os.pathsep.join(filter(None, (
            str(self.folder), os.environ.get('PYTHONPATH'),
        )))}
        stack.enter_context(patch.dict(os.environ, environment))
        stack.enter_context(patch.object(check_suite, 'BUILD', self.folder))
        self.errors = stack.enter_context(redirect_stderr(StringIO()))

    def module(self, name, script):
        (self.folder / f'{name}.py').write_text(script, encoding='utf-8')
        return name

    def test_each_shard_has_eof_on_stdin(self):
        name = self.module('t37_stdin', '''
import sys
import unittest
class Probe(unittest.TestCase):
    def test_eof(self):
        self.assertEqual(sys.stdin.read(), '')
''')
        script = (
            'import check_suite; check_suite.BUILD = check_suite.Path(__import__("sys").argv[1]); '
            f'count, ok, _, _ = check_suite.run_parallel_unittests(({name!r}, "t37_control"), None, 2); '
            'raise SystemExit(0 if ok and count else 1)'
        )
        self.module('t37_control', '''
import unittest
class Control(unittest.TestCase):
    def test_passes(self):
        pass
''')
        run = subprocess.run((sys.executable, '-B', '-c', script, str(self.folder)),
                             input='parent input\n', encoding='utf-8', capture_output=True, timeout=15)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_reports_crashes_in_completion_order_and_distinguishes_written_reports(self):
        marker = self.folder / 'fast-reported'

        class Capture(StringIO):
            def write(self, value):
                if 'shard 2' in value:
                    marker.touch()
                return super().write(value)

        slow = self.module('t37_slow', f'''
from pathlib import Path
from time import monotonic, sleep
import unittest
class Slow(unittest.TestCase):
    def test_waits_for_the_parent_to_report_the_fast_shard(self):
        deadline = monotonic() + 5
        while not Path({str(marker)!r}).exists() and monotonic() < deadline:
            sleep(0.02)
        self.assertTrue(Path({str(marker)!r}).exists())
''')
        early = self.module('t37_early', 'import os; os._exit(17)\n')
        late = self.module('t37_late', '''
import atexit
import os
import unittest
atexit.register(lambda: os._exit(19))
class Probe(unittest.TestCase):
    def test_passes(self):
        pass
''')
        for crash, message in (
            (early, 'did not produce a result (exit 17)'),
            (late, 'exited after writing its result (exit 19)'),
        ):
            with self.subTest(crash=crash), redirect_stdout(Capture()) as output:
                marker.unlink(missing_ok=True)
                self.errors.seek(0)
                self.errors.truncate()
                count, ok, _, _ = check_suite.run_parallel_unittests((slow, crash), None, 2)
                self.assertFalse(ok)
                self.assertEqual(count, 1 if crash == early else 2)
                self.assertIn(message, self.errors.getvalue())
                self.assertLess(output.getvalue().index('shard 2/2'), output.getvalue().index('shard 1/2'))

    @unittest.skipUnless(os.name == 'nt' or sys.platform == 'linux',
                         'requires Windows jobs or Linux process groups')
    def test_interrupt_removes_a_shard_and_its_descendant(self):
        ready = self.folder / 'descendant-ready'
        release = self.folder / 'would-survive'
        survived = self.folder / 'descendant-ran'
        descendant = f'''
from pathlib import Path
from time import monotonic, sleep
Path({str(ready)!r}).touch()
deadline = monotonic() + 7
while monotonic() < deadline:
    if Path({str(release)!r}).exists():
        Path({str(survived)!r}).touch()
        break
    sleep(0.02)
'''
        module = self.module('t37_descendants', f'''
import subprocess
import sys
from time import sleep
import unittest
class Probe(unittest.TestCase):
    def test_waits(self):
        subprocess.Popen((sys.executable, '-B', '-c', {descendant!r}))
        sleep(9)
''')

        def wait_for_interrupt(_interval):
            if ready.exists():
                raise KeyboardInterrupt
            self.assertLess(monotonic(), deadline, 'shard did not start its descendant')
            sleep(0.02)

        deadline = monotonic() + 10
        with (patch.object(check_suite, 'sleep', side_effect=wait_for_interrupt, create=True),
              self.assertRaises(KeyboardInterrupt)):
            check_suite.run_parallel_unittests((module,), None, 2)
        self.assertEqual(list(self.folder.glob('unittest-shards-*')), [])
        release.touch()
        sleep(0.2)
        self.assertFalse(survived.exists())

    def test_sanitizer_policy_agrees_with_timeout_and_memory_skips(self):
        example = 'test_native_recovery.NativeRecoveryTests.test_real_gmp_allocation_failure_under_worker_limit'
        for value, expected in ((None, False), ('0', False), ('1', True)):
            with self.subTest(value=value), patch.dict(os.environ):
                if value is None:
                    os.environ.pop('PID_TEST_SANITIZED', None)
                else:
                    os.environ['PID_TEST_SANITIZED'] = value
                self.assertEqual(native_timeout(1), 6 if expected else 1)
                self.assertEqual(example in check_suite.allowed_skips(True), os.name != 'nt' or expected)
