"""Reproducible Python cook/first/hot/memory comparison with commit 605401a.

Independent module graphs, alternating paired samples, literal output checks,
and separate tracemalloc builds. Generated reports stay in ignored build/.
"""
from native_test_paths import ensure_test_paths
ensure_test_paths()
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import platform

from benchmark_components_regression import Isolated, baseline_sources, source_files
from benchmark_runtime_optimizations import python_case
from benchmark_finite_delta import old_fixtures
from pid import Limits, decode, encode
from test_finite_delta import cases


def fixtures():
    result = []
    for name, raw, values in cases():
        result.append((name, raw, values, 101))
    for name, raw, values in old_fixtures():
        result.append((name, raw, values, 101))
    result.append(('NR_guard_supplies', (((0, 1), (3, 4), (2,)),
                  ((5,), (), (3,)), ((6,), (), (4,))),
                  {0: 3, 1: 11, 2: 0, 3: 0, 4: 0, 5: 7, 6: 13}, 101))
    for size in (64, 128):
        raw = tuple(((2*i, 2*i+1), (), (2*size,)) for i in range(size))
        values = {v: 0 for v in range(2*size+1)}
        values.update({0: 3, 1: 11})
        result.append((f'NR_sparse_{size}', raw, values, 101))
        result.append((f'NR_dense_{size}', raw, {v: v+1 for v in values}, 101))
    for size in (32, 64, 128, 256):
        raw = (((0, 1), (), (2,)),)+tuple(((i,), (), (0,)) for i in range(3, size+2))
        values = {v: 0 for v in range(size+2)}
        values.update({0: 3, 1: 17, size+1: 7})
        result.append((f'sparse_finite_delta_{size}', raw, values, 101))
        chain = (((0, 1), (), (2,)),)+tuple(
            ((i,), (), (i+1 if i < size+1 else 0,)) for i in range(3, size+2))
        initial = dict(values); initial[size+1], initial[3] = 0, 7
        result.append((f'forward_finite_delta_{size}', chain, initial, 101))
        if size in (32, 128):
            result.append((f'dense_finite_delta_{size}', raw,
                           {v: v+1 for v in range(size+2)}, 101))
    for name, raw, original, steps in result:
        pid, labels = encode(raw, limits=Limits(max_depth=0))
        values = tuple(original[v] for v, _ in sorted(labels.items(), key=lambda item: item[1]))
        yield dict(name=name, kind='program', pid=pid, program=decode(pid, limits=Limits(max_depth=0)),
                   values=values, T=steps, stop=labels[raw[0][0][0]])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=int, default=7)
    parser.add_argument('--loops', type=int, default=5000)
    parser.add_argument('--output', type=Path, default=Path('build/calendar_python.json'))
    args = parser.parse_args()
    here = Path(__file__).resolve().parent
    args.output = args.output.resolve()
    if here not in args.output.parents or args.samples < 1 or args.loops < 1:
        parser.error('positive samples/loops and an output inside the repository are required')
    commit, baseline = baseline_sources('605401a')
    current = source_files()
    contexts = [Isolated(baseline, 'calendar_baseline'), Isolated(current, 'calendar_current')]
    try:
        report = dict(format='pid-calendar-python-v1', baseline_commit=commit,
                      utc=datetime.now(timezone.utc).isoformat(), python=platform.python_version(),
                      sources_sha256=[{name: hashlib.sha256(data).hexdigest() for name, data in sources.items()}
                                      for sources in (baseline, current)], cases=[])
        for case in fixtures():
            result = python_case(contexts, case, args)
            report['cases'].append(result)
            print(case['name'], 'apply', round(result['warm_apply']['ratio'], 3),
                  'zero', round(result['warm_first_zero']['ratio'], 3), flush=True)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
    finally:
        for context in contexts:
            context.close()


if __name__ == '__main__':
    main()
