"""Run the canonical native self-tests and Python discovery with strict skips."""

import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from native_test_paths import BUILD, native_executable


ROOT = BUILD.parent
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


def allowed_skips(wal_available):
    skips = {}
    if os.name != 'nt' or os.getenv('PID_TEST_SANITIZED'):
        for test in (
            'test_native_recovery.NativeRecoveryTests.test_real_gmp_allocation_failure_under_worker_limit',
            'test_compiler_wire.NativeCompilerWireTests.test_real_oom_keeps_confirmed_binary_learning',
            'test_compiler_batch_native.CompilerBatchNative.test_real_oom_keeps_the_batch_prefix_and_analysis_handle',
        ):
            skips[test] = 'requires a Windows Job memory limit without ASan'
    if os.name != 'nt':
        for name in ('test_real_memory_limit_preserves_confirmed_state',
                     'test_parent_exit_stops_busy_child'):
            skips[f'test_worker_lifecycle.WindowsWorkerOwnership.{name}'] = (
                'Windows Job Objects required')
    if not hasattr(os, 'openpty'):
        for name in ('NativeReplTests', 'PythonReplTests'):
            skips[f'test_repl.{name}.test_terminal_history_is_global_and_preserves_editing'] = (
                'requires an accessible POSIX pseudo-terminal')
        for name in ('test_interrupted_read_and_escape', 'test_hangup_ends_input',
                     'test_termination_restores_terminal', 'test_ignored_signal_stays_ignored'):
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sqlite-profile', choices=('normal', 'corrected'), default='normal')
    parser.add_argument('--native-dir', type=Path,
                        default=os.environ.get('PID_TEST_NATIVE_DIR') or BUILD)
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
    BUILD.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=BUILD, prefix='sqlite-profile-') as folder:
        native = native_executable('test_sqlite_profile')
        path = Path(folder) / 'wal.sqlite'
        corrected = args.sqlite_profile == 'corrected'
        probe = subprocess.run((native, args.sqlite_profile, str(path)), cwd=ROOT,
                               check=True, stdout=subprocess.PIPE, text=True)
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
    for name, *arguments in SELF_TESTS:
        path = native_executable(name)
        print(f'Native self-test {path.name} {" ".join(arguments)}'.rstrip(), flush=True)
        subprocess.run((path, *arguments), cwd=ROOT, check=True)

    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(
        unittest.defaultTestLoader.discover(str(ROOT), top_level_dir=str(ROOT)))
    allowed = allowed_skips(python_wal)
    unexpected = [(test.id(), reason) for test, reason in result.skipped
                  if allowed.get(test.id()) != reason]
    for test, reason in unexpected:
        print(f'Unexpected skip: {test}: {reason}', file=sys.stderr)
    if not result.testsRun:
        print('No Python tests discovered', file=sys.stderr)
    return 0 if result.testsRun and result.wasSuccessful() and not unexpected else 1


if __name__ == '__main__':
    raise SystemExit(main())
