"""Run final D0 conformance against the four already-built native variants."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
import unittest

from native_test_paths import INFORMATION, UTESTS, source_directories


HERE = Path(__file__).resolve().parents[1]
BUILD = HERE/'build'
NATIVE = ('test_d0_cpp.NativeD0Tests', 'test_d0_guarded.NativeGuardedMathTests',
          'test_d0_guarded_sqlite', 'test_d0_sqlite',
          'test_l0_components.NativeL0ComponentTests', 'test_l0_sqlite',
          'test_nonrenewable.NativeNonrenewableTests', 'test_nonrenewable_sqlite',
          'test_finite_d0.NativeFiniteD0Tests', 'test_finite_d0_sqlite',
          'test_hot_d0.NativeHotD0Tests', 'test_hot_d0_sqlite')
NO_SQLITE = tuple(name for name in NATIVE if 'sqlite' not in name)
ASAN_EXCLUDED = (
    'test_d0_cpp.NativeD0Tests.test_errors_do_not_poison_batch',
    'test_d0_sqlite.SQLiteD0Tests.test_cpp_failed_save_rolls_back_and_engine_remains_usable',
    'test_d0_sqlite.SQLiteD0Tests.test_cpp_load_is_atomic_on_incompatible_file',
    'test_l0_components.NativeL0ComponentTests.test_pending_errors_do_not_return_fabricated_whole_values',
    'test_l0_sqlite.NativeComponentSQLiteTests.test_corrupt_structural_relationships_do_not_poison_empty_engine',
    'test_nonrenewable.NativeNonrenewableTests.test_errors_do_not_convert_unknown_masks_or_renewable_sources_to_results',
    'test_nonrenewable_sqlite.NativeNonrenewableSQLiteTests.test_malformed_event_background_and_observations_load_atomically',
    'test_finite_d0_sqlite.NativeFiniteD0SQLiteTests.test_native_rejects_malformed_finite_records_atomically',
    'test_hot_d0_sqlite.NativeHotD0SQLiteTests.test_native_malformed_hot_records_fail_atomically',
)


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def fingerprint(path):
    return dict(path=str(path.relative_to(HERE)), bytes=path.stat().st_size,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def sources():
    return {p.name: fingerprint(p)['sha256'] for directory in source_directories()
            for pattern in ('*.py', '*.cpp', '*.hpp', '*.c', '*.h')
            for p in directory.glob(pattern)}


def validation_binary(name):
    if name == 'd0-asan.exe':
        isolated = BUILD/'clang-asan'/name
        if isolated.is_file():
            return isolated
    return BUILD/name


def main():
    os.chdir(HERE)
    before = sources()
    report = dict(format='pid-hot-d0-validation-v1', status='RUNNING',
        created_utc=datetime.now(timezone.utc).isoformat(), python=sys.version,
        platform=platform.platform(), source_sha256=before, runs=[],
        scope='D0 finite-supply hot paths and existing strict irreplenishable deltas; replenishable deltas remain pending',
        asan_instrumentation_disabled=False,
        asan_exclusions_reason='Windows Clang 19.1.5 exception-unwind instrumentation defect already isolated in finite_d0_validation.json; intentional native throws are covered by full MSVC and normal Clang tests',
        binaries=[fingerprint(validation_binary(name)) for name in
                  ('d0.exe', 'd0-clang.exe', 'd0-asan.exe', 'd0-nosqlite.exe')],
        codec_git_diff=subprocess.check_output(['git', 'diff', '--', 'pid.py', 'Codepp/pid.c', 'Codepp/pid.h', 'Documents/FORMAT.md'], cwd=HERE).decode())
    if report['codec_git_diff']:
        raise AssertionError('enumeration files changed')
    for variant in ('msvc', 'clang', 'asan', 'nosqlite'):
        executable = validation_binary('d0.exe' if variant == 'msvc' else 'd0-'+variant+'.exe')
        os.environ['D0_CPP_EXE'] = str(executable)
        if variant == 'msvc':
            suite = unittest.defaultTestLoader.discover(str(UTESTS), pattern='test*.py', top_level_dir=str(UTESTS))
        else:
            suite = unittest.defaultTestLoader.loadTestsFromNames(NO_SQLITE if variant == 'nosqlite' else NATIVE)
        loaded = list(flatten(suite))
        excluded = set(ASAN_EXCLUDED) if variant == 'asan' else set()
        if not excluded <= {test.id() for test in loaded}:
            raise AssertionError('an ASAN exclusion was renamed')
        tests = [test for test in loaded if test.id() not in excluded]
        log = BUILD/('hot_'+variant+'_tests.log')
        start = time.perf_counter()
        with log.open('w', encoding='utf-8') as stream:
            result = unittest.TextTestRunner(stream=stream, verbosity=2).run(unittest.TestSuite(tests))
        row = dict(variant=variant, tests=result.testsRun, seconds=time.perf_counter()-start,
            failures=len(result.failures), errors=len(result.errors), success=result.wasSuccessful(),
            skipped=[(test.id(), reason) for test, reason in result.skipped],
            excluded_ids=sorted(excluded), selected_ids=[test.id() for test in tests], log=fingerprint(log))
        report['runs'].append(row)
        report['source_sha256_end'] = sources()
        report['sources_changed_during_run'] = before != report['source_sha256_end']
        report['status'] = 'PASS' if all(r['success'] for r in report['runs']) and not report['sources_changed_during_run'] else 'FAIL'
        (INFORMATION/'hot_d0_validation.json').write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
        print(f"{variant}: {row['tests']} tests, {row['failures']} failures, {row['errors']} errors, {row['seconds']:.3f}s", flush=True)
        if not result.wasSuccessful():
            print(log.read_text(encoding='utf-8'))
            raise SystemExit(1)
    if report['sources_changed_during_run']:
        raise AssertionError('source changed during conformance run')


if __name__ == '__main__':
    main()
