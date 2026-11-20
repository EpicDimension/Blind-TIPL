"""Run the canonical native self-tests and Python discovery with strict skips."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from contextlib import ExitStack, closing, contextmanager
from importlib.util import find_spec
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
import unittest

from lifetime import linux_child_exited, start_worker
from native_test_paths import BUILD, ROOT, UTESTS, ensure_test_paths, native_executable, native_sanitized


ensure_test_paths()
DRIVERS = {
    'PID_C_EXE': 'pid',
    'D0_CPP_EXE': 'd0',
    'D0_ENGINE_EXE': 'd0',
    'D0_CONSOLE_EXE': 'console',
    'L0_CONTROL_EXE': 'test_l0_control_native',
    'L0_GENERIC_EXE': 'test_l0_generic',
    'L0_CLOCK_EXE': 'benchmark_l0_clocks_native',
}
SELF_TESTS = (
    ('test_api',),
    ('test_cubic_convolution_native',),
    ('test_jordan3_native',),
    ('test_l0_core_bound',),
    # The full L0 self-test also runs stable-core and bounded-ray.
    ('test_l0_generic',),
    ('test_matrix_intern_native',),
    ('test_recovery_checkpoint',),
    ('test_l0_lower_reader',),
    ('test_l0_orbit_lifetimes',),
    ('test_l0_orbit_restore',),
)
# These run entirely in their own address spaces and leave no files behind.
PARALLEL_SELF_TESTS = ('test_l0_generic', 'test_l0_orbit_restore', 'test_l0_lower_reader')
DISCOVERED_DRIVERS = (
    'census_l0', 'test_l0_topology_native', 'test_small_power_native',
    'test_finite_returns_monomial', 'test_finite_returns_native',
    'test_finite_returns_sqlite', 'test_positive_fir_native', 'test_plan_prefix_activity',
)
WAL_TESTS = (
    'test_wal_full_checkpoints_are_durable_and_drain_on_close',
    'test_wal_full_close_preserves_commits_with_pinned_reader',
    'test_batch_keeps_existing_wal_for_64_exits_and_preserves_it_at_eof',
    'test_batch_wal_byte_threshold_drains_and_tolerates_a_pinned_reader',
)
MCP_TESTS = {
    f'test_pid_service_mcp.StdioAcceptance.{name}' for name in (
        'test_two_clients_share_durable_jobs_and_match_cli',
        'test_cancellation_and_unicode_result_pages',
        'test_gmp_oom_recovers_and_keeps_checkpoint',
        'test_submit_keeps_retry_hint_when_gateway_response_is_missing',
    )
}


class SuiteResult(unittest.TextTestResult):
    def __init__(self, *args, timings=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed_mcp = set()
        self.timings = timings

    def startTest(self, test):
        if self.timings is not None:
            self.started = perf_counter()
        super().startTest(test)

    def stopTest(self, test):
        super().stopTest(test)
        if self.timings is not None:
            self.timings.append((test.id(), perf_counter() - self.started))

    def addSuccess(self, test):
        super().addSuccess(test)
        if (name := test.id()) in MCP_TESTS:
            self.passed_mcp.add(name)


@contextmanager
def record_time(timings, name):
    started = perf_counter()
    try:
        yield
    finally:
        if timings is not None:
            timings.append((name, perf_counter() - started))


def run_parallel_self_tests(timings, jobs):
    paths = [native_executable(name) for name in PARALLEL_SELF_TESTS]

    def run(path):
        started = perf_counter()
        result = subprocess.run((path,), cwd=ROOT, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, errors='replace')
        return result, perf_counter() - started

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        results = list(pool.map(run, paths))
    for path, (result, elapsed) in zip(paths, results):
        print(f'Native self-test {path.name}', flush=True)
        if result.stdout:
            print(result.stdout, end='', flush=True)
        if timings is not None:
            timings.append((path.name, elapsed))
    for result, _ in results:
        result.check_returncode()


def run_self_tests(timings, jobs):
    for name, *arguments in SELF_TESTS:
        if jobs > 1 and name in PARALLEL_SELF_TESTS:
            if name == PARALLEL_SELF_TESTS[0]:
                run_parallel_self_tests(timings, jobs)
            continue
        path = native_executable(name)
        print(f'Native self-test {path.name} {" ".join(arguments)}'.rstrip(), flush=True)
        with record_time(timings, path.name):
            subprocess.run((path, *arguments), cwd=ROOT, check=True)


def run_unittest(tests, methods):
    return unittest.TextTestRunner(stream=sys.stdout, verbosity=2,
                                   resultclass=partial(SuiteResult, timings=methods)).run(tests)


def unittest_summary(result):
    return (result.testsRun, result.wasSuccessful(),
            [(test.id(), reason) for test, reason in result.skipped],
            result.passed_mcp)


def run_unittest_shard(report, timed, names):
    methods = [] if timed == '1' else None
    tests = unittest.defaultTestLoader.loadTestsFromNames(names)
    count, ok, skipped, mcp = unittest_summary(run_unittest(tests, methods))
    with open(report, 'w', encoding='utf-8') as output:
        json.dump((count, ok, skipped, sorted(mcp), methods), output)


class _ShardProcess:
    def __init__(self, command, log, env):
        self.close_job = None
        with log.open('wb') as output:
            self.process = start_worker(
                subprocess.Popen, command, cwd=ROOT, env=env, stdin=subprocess.PIPE,
                stdout=output, stderr=subprocess.STDOUT, start_new_session=sys.platform == 'linux',
                preserve_group=True,
            )
        try:
            with self.process.stdin as gate:
                if os.name == 'nt':
                    from pid_worker import _own_worker_windows

                    self.close_job = _own_worker_windows(self.process.pid, 0)
                # No test code runs before the parent takes ownership. Closing
                # the gate gives the tests EOF and isolates the parent's stdin.
                gate.write(b'1')
        except BaseException:
            self.close()
            raise

    def finished(self):
        if sys.platform == 'linux':
            return linux_child_exited(self.process) is not False
        return self.process.poll() is not None

    def close(self):
        process = self.process
        try:
            if self.close_job is not None:
                close_job, self.close_job = self.close_job, None
                close_job()
            elif sys.platform == 'linux':
                if linux_child_exited(process) is not None:
                    # Keep the PID reserved until the group is terminated,
                    # even if its leader has already exited.
                    os.killpg(process.pid, signal.SIGKILL)
            elif process.returncode is None:
                process.kill()
        except ProcessLookupError:
            pass
        return process.wait()


def run_parallel_unittests(names, methods, jobs):
    # Keep module fixtures together and give each unittest runner its own
    # interpreter. Tests use temporary folders or ephemeral ports for state.
    command = """import sys
if sys.stdin.buffer.read(1) != b'1':
    sys.exit(1)
from check_suite import run_unittest_shard
run_unittest_shard(sys.argv[1], sys.argv[2], sys.argv[3:])
"""
    env = dict(os.environ, PYTHONIOENCODING='utf-8:replace')
    jobs = min(jobs, len(names))
    if not jobs:
        return 0, False, [], set()
    count, ok, skipped, mcp = 0, True, [], set()
    with TemporaryDirectory(dir=BUILD, prefix='unittest-shards-') as folder, ExitStack() as cleanup:
        pending = {}
        for index in range(jobs):
            report = Path(folder) / f'{index}.json'
            log = report.with_suffix('.log')
            process = _ShardProcess(
                (sys.executable, '-B', '-c', command, str(report), str(int(methods is not None)),
                 *names[index::jobs]), log, env)
            cleanup.callback(process.close)
            pending[index+1] = process, report, log
        while pending:
            finished = [index for index, (process, _, _) in pending.items() if process.finished()]
            if not finished:
                sleep(0.02)
                continue
            for index in finished:
                process, report, log = pending.pop(index)
                status = process.close()
                print(f'Unittest shard {index}/{jobs}', flush=True)
                print(log.read_text(encoding='utf-8', errors='replace'), end='', flush=True)
                if not report.is_file():
                    print(f'Unittest shard {index} did not produce a result (exit {status})',
                          file=sys.stderr, flush=True)
                    ok = False
                    continue
                try:
                    shard_count, shard_ok, shard_skips, shard_mcp, shard_methods = json.loads(
                        report.read_text(encoding='utf-8'))
                except (OSError, ValueError) as error:
                    print(f'Unittest shard {index} wrote an invalid result (exit {status}): {error}',
                          file=sys.stderr, flush=True)
                    ok = False
                    continue
                if status:
                    print(f'Unittest shard {index} exited after writing its result (exit {status})',
                          file=sys.stderr, flush=True)
                count += shard_count
                ok = ok and status == 0 and shard_ok and shard_count > 0
                skipped.extend(shard_skips)
                mcp.update(shard_mcp)
                if methods is not None:
                    methods.extend(shard_methods)
    print(f'Python tests across {jobs} shards: {count}, skipped={len(skipped)}', flush=True)
    return count, ok, skipped, mcp


def report_timings(phases, executables, tests):
    for kind, records in (('phase', phases), ('executable', executables), ('test', tests)):
        for name, elapsed in records:
            print(f'Timing {kind} {name} {elapsed:.6f}s')
    if summary := os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(summary, 'a', encoding='utf-8') as output:
            print('### Test timings\n\n| Phase | Seconds |\n| --- | ---: |', file=output)
            for name, elapsed in phases:
                print(f'| {name} | {elapsed:.3f} |', file=output)
            for title, records in (('Native self-tests and SQLite probe', executables),
                                   ('Slowest 15 unittest methods', tests)):
                print(f'\n#### {title}\n\n| Test | Seconds |\n| --- | ---: |', file=output)
                for name, elapsed in sorted(records, key=lambda record: -record[1])[:15]:
                    print(f'| `{name}` | {elapsed:.3f} |', file=output)


def allowed_skips(wal_available, *, require_mcp=False):
    skips = {}
    if not require_mcp and find_spec('mcp') is None:
        skips.update(dict.fromkeys(MCP_TESTS, 'requires the optional MCP SDK'))
    if not os.environ.get('PID_TEST_MARIADB_JSON'):
        from test_pid_service_mariadb import MariaDBIntegrationTests

        for test in unittest.defaultTestLoader.getTestCaseNames(MariaDBIntegrationTests):
            skips[f'test_pid_service_mariadb.MariaDBIntegrationTests.{test}'] = 'MariaDB test database not configured'
    if os.name != 'nt' or native_sanitized():
        for test in (
            'test_native_recovery.NativeRecoveryTests.test_real_gmp_allocation_failure_under_worker_limit',
            'test_compiler_wire.NativeCompilerWireTests.test_real_oom_keeps_confirmed_binary_learning',
            'test_compiler_batch_native.CompilerBatchNative.test_real_oom_keeps_the_batch_prefix_and_analysis_handle',
        ):
            skips[test] = 'requires a Windows Job memory limit without ASan'
    if os.name != 'nt':
        for name in ('test_managed_python_pid_preserves_interpreter_and_environment',
                     'test_real_memory_limit_preserves_confirmed_state',
                     'test_parent_exit_stops_busy_child'):
            skips[f'test_worker_lifecycle.WindowsWorkerOwnership.{name}'] = (
                'Windows Job Objects required')
        skips['test_pid_service_runtime.ServiceRuntimeTests.test_configured_memory_limit_is_per_process'] = (
            'Windows Job Objects required')
        skips['test_sqlite_connections.CacheConnectionTests.test_batch_reopens_readonly_writer_after_permission_repair'] = (
            'requires Windows file attributes')
    if sys.platform != 'linux':
        skips['test_pid_service_runtime.ServiceRuntimeTests.test_linux_graceful_close_retires_only_its_own_descendants'] = (
            'Linux process groups required')
        for name in ('test_python_parent_exit_stops_idle_and_busy_workers',
                     'test_python_start_rejects_already_dead_parent',
                     'test_python_ownership_outlives_the_calling_thread',
                     'test_native_parent_exit_and_unrelated_pipe'):
            skips[f'test_worker_lifecycle.LinuxWorkerOwnership.{name}'] = (
                'Linux worker ownership required')
    if os.name != 'nt' and sys.platform != 'linux':
        skips['test_check_suite.RunnerTests.test_interrupt_removes_a_shard_and_its_descendant'] = (
            'requires Windows jobs or Linux process groups')
    if not hasattr(os, 'openpty'):
        for name in ('NativeReplTests', 'PythonReplTests'):
            skips[f'test_repl.{name}.test_terminal_history_is_global_and_preserves_editing'] = (
                'requires an accessible POSIX pseudo-terminal')
        for name in ('test_interrupted_read_and_escape', 'test_hangup_ends_input',
                     'test_termination_restores_terminal', 'test_ignored_signal_stays_ignored',
                     'test_open_oversized_frame_is_rejected_before_delimiter'):
            skips[f'test_repl.PosixTerminalTests.{name}'] = (
                'requires an accessible POSIX pseudo-terminal')
    if not wal_available:
        for name in WAL_TESTS:
            skips[f'test_sqlite_connections.CacheConnectionTests.{name}'] = 'requires corrected SQLite'
    old = ROOT.parent
    if not ((old/'Final_pid_system'/'codec.py').is_file() and
            (old/'Virtual_pid_system'/'L3'/'codec.py').is_file()):
        for name in ('test_final_compatibility', 'test_virtual_bounded_l0_compatibility'):
            skips[f'test_codec.CodecTests.{name}'] = 'historical source files are unavailable'
    return skips


def check_sqlite_profile(parser, corrected, timings):
    BUILD.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=BUILD, prefix='sqlite-profile-') as folder:
        native = native_executable('test_sqlite_profile')
        path = Path(folder) / 'wal.sqlite'
        command = (native, 'corrected' if corrected else 'normal', str(path))
        with record_time(timings, native.name):
            probe = subprocess.run(command, cwd=ROOT, check=True, stdout=subprocess.PIPE, text=True)
        print(f'Native SQLite {probe.stdout.strip()}', flush=True)
        if corrected:
            with closing(sqlite3.connect(path)) as db:
                source = db.execute('SELECT sqlite_source_id()').fetchone()[0]
                bindings = db.execute('SELECT count(*) FROM l0_programs').fetchone()[0]
                integrity = db.execute('PRAGMA quick_check').fetchone()[0]
            if probe.stdout.strip() != source:
                parser.exit(1, 'Corrected profile requires matching native and Python SQLite sources.\n')
            if (bindings, integrity) != (1, 'ok'):
                parser.exit(1, 'Python could not read the native WAL FULL checkpoint.\n')


def main():
    started = perf_counter()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sqlite-profile', choices=('normal', 'corrected'), default='normal')
    parser.add_argument('--native-dir', type=Path,
                        default=os.environ.get('PID_TEST_NATIVE_DIR') or BUILD)
    parser.add_argument('--require-mcp', action='store_true',
                        default=os.environ.get('PID_TEST_REQUIRE_MCP') == '1')
    parser.add_argument('--timings', action='store_true',
                        help='report phases, native self-tests and every unittest method')
    parser.add_argument('--native-jobs', type=int, choices=(1, 2), default=1,
                        help='run independent native self-tests with up to two processes')
    parser.add_argument('--jobs', type=int, choices=range(1, 5), default=1,
                        help='run unittest modules in up to four separate processes')
    args = parser.parse_args()

    from d0_sqlite import SqliteWindow

    native_dir = args.native_dir.resolve()
    os.chdir(ROOT)
    os.environ['PID_TEST_NATIVE_DIR'] = str(native_dir)
    print(f'Native binaries {native_dir}', flush=True)
    python_wal = SqliteWindow.wal_full_available()
    if args.sqlite_profile == 'corrected' and not python_wal:
        parser.exit(1, f'Corrected profile requires corrected Python SQLite (loaded {sqlite3.sqlite_version}).\n')
    print(f'Python SQLite {sqlite3.sqlite_version} ({args.sqlite_profile} profile)', flush=True)
    if args.require_mcp:
        if sys.version_info < (3, 11):
            parser.exit(1, 'MCP acceptance requires Python 3.11 or newer.\n')
        from test_pid_service_mcp import MCPServer

        if MCPServer is None:
            parser.exit(1, 'MCP acceptance requires an importable optional MCP SDK.\n')

    for variable, name in DRIVERS.items():
        path = native_executable(name)
        if not path.is_file():
            parser.exit(1, f'Missing test binary {path}\n')
        os.environ[variable] = str(path)

    required = {*DRIVERS.values(), *DISCOVERED_DRIVERS, *(row[0] for row in SELF_TESTS),
                'test_sqlite_profile'}
    if hasattr(os, 'openpty'):
        required.add('test_console_terminal_native')
    for name in sorted(required):
        if not (path := native_executable(name)).is_file():
            parser.exit(1, f'Missing test binary {path}\n')
    phases, executables, methods = ([], [], []) if args.timings else (None, None, None)
    if phases is not None:
        phases.append(('Runner setup', perf_counter() - started))
    try:
        with record_time(phases, 'SQLite profile'):
            check_sqlite_profile(parser, args.sqlite_profile == 'corrected', executables)
        with record_time(phases, 'Native self-tests (wall time)'):
            run_self_tests(executables, args.native_jobs)
        with record_time(phases, 'Unittest discovery'):
            # Only UTests/ belongs to the suite, even when there are local worktrees.
            names = [path.stem for path in sorted(UTESTS.glob('test_*.py')) if path.is_file()]
            if args.jobs == 1:
                tests = unittest.defaultTestLoader.loadTestsFromNames(names)
        with record_time(phases, 'Unittest (wall time)'):
            if args.jobs == 1:
                count, ok, skipped, passed_mcp = unittest_summary(run_unittest(tests, methods))
            else:
                count, ok, skipped, passed_mcp = run_parallel_unittests(names, methods, args.jobs)
        if phases is not None and args.jobs == 1:
            # Class/module fixtures sit outside startTest/stopTest, along with runner overhead.
            phases.append(('Fixtures and runner overhead', phases[-1][1]-sum(t for _, t in methods)))
    finally:
        if phases is not None:
            report_timings(phases, executables, methods)
    allowed = allowed_skips(python_wal, require_mcp=args.require_mcp)
    unexpected = [(test, reason) for test, reason in skipped if allowed.get(test) != reason]
    for test, reason in unexpected:
        print(f'Unexpected skip: {test}: {reason}', file=sys.stderr)
    if not count:
        print('No Python tests discovered', file=sys.stderr)
    missing_mcp = MCP_TESTS - set(passed_mcp) if args.require_mcp else set()
    for test in sorted(missing_mcp):
        print(f'Required MCP test did not pass: {test}', file=sys.stderr)
    return 0 if count and ok and not unexpected and not missing_mcp else 1


if __name__ == '__main__':
    raise SystemExit(main())
