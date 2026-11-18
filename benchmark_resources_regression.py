"""Paired Python controls against the exact pre-reserve commit dc54a83."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from native_test_paths import INFORMATION

from benchmark_components_regression import Isolated, baseline_sources, source_files
from benchmark_calendar_python import fixtures
from benchmark_runtime_optimizations import python_case
from benchmark_runtime_optimizations import native_case
from benchmark_finite_d0_focus import affinity_policy

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=int, default=5)
    parser.add_argument('--loops', type=int, default=500)
    parser.add_argument('--native-baseline', type=Path)
    parser.add_argument('--native-current', type=Path)
    parser.add_argument('--native-loops', type=int, default=8000)
    args = parser.parse_args()
    if args.samples < 1 or args.loops < 1:
        parser.error('positive sample and loop counts required')
    commit, baseline = baseline_sources('dc54a83')
    current = source_files()
    args.affinity, args.pin = dict(enabled=False), None
    if args.native_baseline is not None or args.native_current is not None:
        if args.native_baseline is None or args.native_current is None:
            parser.error('provide both native executable paths')
        args.affinity, args.pin = affinity_policy()
    contexts = [Isolated(baseline, 'resources_previous'), Isolated(current, 'resources_current')]
    report = dict(format='pid-resources-regression-v1', baseline_commit=commit,
        created_utc=datetime.now(timezone.utc).isoformat(),
        sources_sha256=[{name: hashlib.sha256(data).hexdigest() for name, data in source.items()}
                        for source in (baseline, current)], cases=[], native_cases=[],
        native_affinity=args.affinity)
    if args.native_baseline is not None:
        report['native_binary_sha256'] = {label: hashlib.sha256(path.read_bytes()).hexdigest()
            for label, path in (('baseline', args.native_baseline), ('current', args.native_current))}
    try:
        for case in fixtures():
            if case['name'] not in ('single', 'shared_refill', 'late_refill', 'never_refill',
                    'D0_chain', 'D0_guarded', 'NR_single', 'NR_shared', 'NR_guard_supplies',
                    'NR_sparse_64', 'NR_dense_64', 'sparse_finite_delta_64', 'forward_finite_delta_64'):
                continue
            result = python_case(contexts, case, args)
            report['cases'].append(result)
            print(case['name'], 'apply', round(result['warm_apply']['ratio'], 3),
                  'zero', round(result['warm_first_zero']['ratio'], 3), flush=True)
            if args.native_baseline is not None:
                native = native_case((args.native_baseline, args.native_current), case, args)
                report['native_cases'].append(native)
                print(case['name'], 'native apply', round(native['apply_ratio'], 3),
                      'zero', round(native['zero_ratio'], 3), flush=True)
        if source_files() != current:
            raise RuntimeError('sources changed during comparison')
        report['status'] = 'PASS'
        (INFORMATION/'resources_regression_benchmarks.json').write_text(json.dumps(report, indent=2)+'\n')
    finally:
        for context in contexts:
            context.close()


if __name__ == '__main__':
    main()
