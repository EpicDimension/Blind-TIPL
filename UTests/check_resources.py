"""Conformance of finite reserves, exact reductions, and previous engines."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest

import check_finite_delta as previous
from native_test_paths import INFORMATION, UTESTS, project_file, source_directories

HERE = Path(__file__).resolve().parents[1]


def hashes():
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for directory in source_directories()
            for pattern in ('*.py', '*.cpp', '*.hpp', '*.c', '*.h') for p in directory.glob(pattern)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for variant in ('msvc', 'clang', 'asan', 'nosqlite'):
        parser.add_argument('--'+variant, type=Path)
    parser.add_argument('--output', type=Path, default=INFORMATION/'resources_validation.json')
    args = parser.parse_args()
    os.chdir(HERE)
    before = hashes()
    report = dict(status='RUNNING', format='pid-resources-validation-v1',
        created_utc=datetime.now(timezone.utc).isoformat(), python=sys.version,
        baseline_commit='5072aae', source_sha256=before, runs=[],
        scope='At least one certified finite-supply source per delta; original-cut dead rows and synchronized-pair quotients; all earlier execution families',
        asan_exclusions_reason='Pre-existing Windows Clang exception-unwind defect; controlled native errors are covered by complete MSVC and ordinary Clang runs')
    for name in ('pid.py', 'pid.c', 'pid.h', 'FORMAT.md'):
        if project_file(name).read_bytes() != subprocess.check_output(
                ['git', 'show', f'5072aae:{name}'], cwd=HERE):
            raise AssertionError('enumeration changed')
    for variant in ('msvc', 'clang', 'asan', 'nosqlite'):
        path = getattr(args, variant)
        if path is None:
            continue
        path = path.resolve(strict=True)
        os.environ['D0_CPP_EXE'] = str(path)
        if variant == 'nosqlite':
            names = previous.NO_SQLITE+('test_calendar_optimizations', 'test_calendar_cpp',
                                       'test_resources.NativeResourceTests',
                                       'test_resource_numeric_kernels', 'test_resource_optimizations_math',
                                       'test_resource_clock_cycles')
            suite = unittest.defaultTestLoader.loadTestsFromNames(names)
        else:
            suite = unittest.defaultTestLoader.discover(str(UTESTS), pattern='test*.py', top_level_dir=str(UTESTS))
        loaded = list(previous.previous.flatten(suite))
        exclusions = (set(previous.ASAN_EXCLUDED) | {
            'test_runtime_optimizations.RuntimeOptimizationTests.test_native_rejects_corrupt_scatter_descriptor_atomically',
            'test_scatter_d0.NativeScatterTests.test_descriptor_edge_cases_rejected_by_both_backends',
            'test_resources_sqlite.ResourceSQLiteTests.test_corrupt_resource_certificate_is_rejected_by_both_backends',
            'test_cache_resource_optimizations.ResourceTailSnapshot.test_corrupt_tail_coordinates_and_references_are_rejected',
        }) if variant == 'asan' else set()
        tests = [t for t in loaded if t.id() not in exclusions and
                 not (variant == 'nosqlite' and 'sqlite' in t.id().lower())]
        log = HERE/'build'/('resources_'+variant+'_tests.log')
        started = time.perf_counter()
        with log.open('w', encoding='utf-8') as stream:
            result = unittest.TextTestRunner(stream=stream, verbosity=2).run(unittest.TestSuite(tests))
        row = dict(variant=variant, executable=str(path.relative_to(HERE)),
            binary_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), tests=result.testsRun,
            seconds=time.perf_counter()-started, success=result.wasSuccessful(),
            failures=len(result.failures), errors=len(result.errors),
            excluded_ids=sorted(exclusions & {t.id() for t in loaded}),
            skipped=[(t.id(), reason) for t, reason in result.skipped], log=str(log.relative_to(HERE)))
        report['runs'].append(row)
        report['sources_changed_during_run'] = hashes() != before
        report['status'] = 'PASS' if all(r['success'] for r in report['runs']) and not report['sources_changed_during_run'] else 'FAIL'
        args.output.write_text(json.dumps(report, indent=2)+'\n')
        print(f"{variant}: {row['tests']} tests, success={row['success']}, {row['seconds']:.2f}s", flush=True)
        if not result.wasSuccessful():
            print(log.read_text(encoding='utf-8'))
            raise SystemExit(1)
    if not report['runs']:
        parser.error('select at least one compiled native variant')
    if report['sources_changed_during_run']:
        raise AssertionError('sources changed during validation')


if __name__ == '__main__':
    main()
