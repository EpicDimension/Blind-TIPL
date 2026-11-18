"""Paired resource-family benchmarks against the exact 5072aae revision.

Small cases use an independent finite-state interpreter, while large cases
use scalar sums. Alternating measurements separate cooking from hot queries.
All generated reports stay in the repository; no benchmark imports old projects.
"""
from native_test_paths import ensure_test_paths, project_file
ensure_test_paths()
import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
from functools import lru_cache
import gc
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import sys
import time
import tracemalloc
from unittest.mock import patch
from math import isqrt

import numpy as np

from benchmark_components_regression import Isolated, baseline_sources, source_files
import benchmark_runtime_optimizations as runtime
from pid import Limits, encode
from test_d0_sqlite import Native
from test_resource_optimizations_math import (geometric_program, polynomial_program,
    polynomial_debit, functional_program, alternating_crossing)
from test_resources import directed, first_zeros, periodic_resource

HERE = Path(__file__).resolve().parent
BASELINE = '5072aae'
runtime.COUNTERS += ('resources', 'resource_operators', 'resource_edges',
                     'resource_blocks', 'resource_powers', 'reductions', 'reduction_modes')


@lru_cache(maxsize=2048)
def oracle(program, values):
    return first_zeros(program, values)


def normalized(name, raw, initial, count=31, stop=None):
    pid, labels = encode(raw, limits=Limits(max_depth=0))
    program = tuple(tuple(tuple(labels[v] for v in role) for role in row) for row in raw)
    values = tuple(initial[v] for v, _ in sorted(labels.items(), key=lambda item: item[1]))
    return dict(name=name, kind='program', pid=pid, program=program, values=values,
                T=count, stop=labels[raw[0][0][-1] if stop is None else stop]), labels


def small_workloads():
    for name, raw, initial in directed():
        yield normalized(name, raw, initial)[0]
    for periods in ((3, 5), (11, 13)):
        raw, initial = periodic_resource(periods)
        for count in (3, 31, 1000):
            yield normalized('clock_'+'_'.join(map(str, periods))+f'_T{count}',
                             raw, initial, count, stop=0)[0]
    for case in runtime.matrix_cases():
        yield dict(case, kind='matrix')


def large_workloads():
    fuel = (1 << 5000)+7
    raw = (((0,), (), (1,)), ((1, 2), (), (0,)))
    case, labels = normalized('division_fuel5000_T6000', raw,
                              {0: 3, 1: 0, 2: fuel}, 1 << 6000, stop=2)
    output = {0: 0, 1: 3, 2: 0}
    yield dict(case, expected=tuple(output[v] for v in sorted(labels, key=labels.get)),
               first=(fuel+2)//3)
    for factor in (2, 3, 5):
        raw, width = geometric_program(factor)
        initial = dict.fromkeys(range(width), 0)
        initial.update({0: 3, 1: fuel})
        case, labels = normalized(f'geometric_q{factor}_fuel5000', raw, initial,
                                  10**100, stop=1)
        crossing, spent, rate = 0, 0, 3
        while spent < fuel:
            spent += rate
            rate *= factor
            crossing += 1
        output = dict.fromkeys(initial, 0)
        output[0] = 3+(factor-1)*fuel
        yield dict(case, expected=tuple(output[v] for v in sorted(labels, key=labels.get)), first=crossing)
    crossing = (1 << 512)+7
    for degree in (2, 3, 7):
        raw, width, reserve = polynomial_program(degree)
        seeds = tuple(range(2, degree+2))
        fuel = polynomial_debit(seeds, crossing)
        initial = dict.fromkeys(range(width), 0)
        initial.update(enumerate(seeds))
        initial[reserve] = fuel
        case, labels = normalized(f'polynomial_degree{degree}_cross513', raw, initial,
                                  crossing+2, stop=reserve)
        from math import comb
        output = dict.fromkeys(initial, 0)
        for i in range(degree):
            output[i] = sum(comb(crossing+2, j-i)*seeds[j] for j in range(i, degree))
        yield dict(case, expected=tuple(output[v] for v in sorted(labels, key=labels.get)), first=crossing)
    for degree in (8, 12):
        raw, width, reserve = polynomial_program(degree)
        seeds, crossing = tuple(range(2, degree+2)), (1 << 64)+7
        initial = dict.fromkeys(range(width), 0)
        initial.update(enumerate(seeds))
        initial[reserve] = polynomial_debit(seeds, crossing)
        case, labels = normalized(f'polynomial_degree{degree}_cross65', raw, initial,
                                  crossing+2, stop=reserve)
        output = dict.fromkeys(initial, 0)
        for i in range(degree):
            output[i] = sum(comb(crossing+2, j-i)*seeds[j] for j in range(i, degree))
        yield dict(case, expected=tuple(output[v] for v in sorted(labels, key=labels.get)), first=crossing)
    fuel = (1 << 512)+7
    initial = {0: 3, 1: 5, 2: 13, 3: fuel, 4: fuel+17,
               5: fuel+31, 6: 0, 7: 0, 8: 0, 9: 0}
    case, labels = normalized('functional_three_reserves_fuel513', functional_program(),
                              initial, (1 << 600)+1, stop=5)
    output = dict.fromkeys(initial, 0)
    output.update({0: 5, 1: 3, 2: 3})
    yield dict(case, expected=tuple(output[v] for v in sorted(labels, key=labels.get)),
               first=1+alternating_crossing(3, 5, fuel+31-13))
    for count in (32, 128):
        rows = []
        for reserve in range(2, count+2):
            rows.extend((((0, reserve), (), (count+2,)), ((count+2,), (), (0,))))
        rows.extend((((0,), (), (count+3, count+4)), ((1,), (), (0,)),
                     ((count+3,), (), (0,)), ((count+4,), (), (1,))))
        initial = dict.fromkeys(range(count+5), 0)
        initial[0] = initial[1] = 1
        for reserve in range(2, count+2):
            initial[reserve] = (1 << 300)+reserve
        case, labels = normalized(f'generic_fibonacci_{count}_reserves', tuple(rows), initial, 500, stop=2)
        a, b, debit, first = 1, 1, 0, None
        for turn in range(1, 501):
            debit += a
            a, b = a+b, a
            if first is None and debit >= initial[2]:
                first = turn
        output = dict(initial)
        output[0], output[1] = a, b
        for reserve in range(2, count+2):
            output[reserve] = max(0, initial[reserve]-debit)
        yield dict(case, expected=tuple(output[v] for v in sorted(labels, key=labels.get)), first=first)
    raw = (((0, 3), (), (4,)), ((4,), (), (0,)), ((0,), (), (5,)),
           ((1,), (), (0,)), ((5,), (), (1,)), ((2,), (), (0, 6)), ((6,), (), (2,)))
    def two_phase_debit(turns):
        whole, tail = divmod(turns, 2)
        return 5*whole*whole+5*whole+tail*(2+5*whole)
    for bits in (512, 5000):
        fuel = (1 << bits)+7
        whole = (isqrt(25+20*fuel)-5)//10
        whole += two_phase_debit(2*whole) < fuel
        first = 2*whole-(two_phase_debit(2*whole-1) >= fuel)
        horizon = first+2
        whole, tail = divmod(horizon, 2)
        initial = {0: 2, 1: 3, 2: 5, 3: fuel, 4: 0, 5: 0, 6: 0}
        output = {0: 3+(whole+1)*5 if tail else 2+whole*5,
                  1: 2+whole*5 if tail else 3+whole*5, 2: 5,
                  3: max(0, fuel-two_phase_debit(horizon)), 4: 0, 5: 0, 6: 0}
        case, labels = normalized(f'two_phase_polynomial_fuel{bits+1}', raw, initial, horizon, stop=3)
        yield dict(case, expected=tuple(output[v] for v in sorted(labels, key=labels.get)), first=first)


def measure_large(contexts, executables, case, args):
    engines, pools, cold = [], [], []
    for context in contexts:
        module, codec = context.load('d0'), context.load('pid')
        samples = []
        for _ in range(args.samples):
            pool = module.Pool()
            elapsed, engine = runtime.timed(lambda: pool.analyze(case['pid'], codec.Limits(max_depth=0)))
            structure, _ = runtime.timed(lambda: tuple(part.solver() for part in engine.parts))
            first_apply, result = runtime.timed(lambda: engine.apply(case['values'], case['T']))
            assert result == case['expected'], (case['name'], 'first apply')
            samples.append((elapsed, structure, first_apply))
        assert engine.first_zero(case['values'], case['stop']) == case['first']
        engines.append(engine); pools.append(pool)
        cold.append(dict(zip(('cook', 'structure', 'first_apply'), map(statistics.median, zip(*samples)))))
    apply_calls = tuple(lambda engine=engine: engine.apply(case['values'], case['T']) for engine in engines)
    zero_calls = tuple(lambda engine=engine: engine.first_zero(case['values'], case['stop']) for engine in engines)
    loops = runtime.sample_loops(runtime.timed(apply_calls[0])[0], args.loops)
    zloops = runtime.sample_loops(runtime.timed(zero_calls[0])[0], args.loops)
    before = tuple(runtime.stable(pool) for pool in pools)
    result = dict(name=case['name'], input_bits=max(case['values']).bit_length(),
                  horizon_bits=case['T'].bit_length(), cold_ns=cold,
                  warm_apply=runtime.paired(apply_calls, args.samples, loops),
                  warm_first_zero=runtime.paired(zero_calls, args.samples, zloops),
                  iterations=dict(apply=loops, first_zero=zloops), stats=before)
    assert before == tuple(runtime.stable(pool) for pool in pools), case['name']
    result['tracemalloc'] = []
    for context in contexts:
        gc.collect(); tracemalloc.start()
        pool = context.load('d0').Pool()
        engine = pool.analyze(case['pid'], context.load('pid').Limits(max_depth=0))
        engine.apply(case['values'], case['T'])
        engine.first_zero(case['values'], case['stop'])
        retained, peak = tracemalloc.get_traced_memory(); tracemalloc.stop()
        result['tracemalloc'].append(dict(retained_bytes=retained, peak_bytes=peak))
    if executables:
        readings = [dict(apply=[], zero=[]) for _ in executables]
        with ExitStack() as stack:
            natives, handles = [], []
            text = str(len(case['values']))+' '+' '.join(map(str, case['values']))
            for executable in executables:
                with patch.dict(os.environ, D0_CPP_EXE=str(executable.resolve())):
                    native = stack.enter_context(Native())
                if args.pin is not None:
                    args.affinity['processes'].append(args.pin(native.process))
                natives.append(native)
                meta = native.request(f"analyze {case['pid']} 0 - - -")
                handles.append(meta['id'])
                response = native.request(f"benchl0 {meta['id']} {case['T']} 1 {text}")
                assert tuple(response['values']) == case['expected']
                response = native.request(f"benchfirstzeroknown {meta['id']} {case['stop']} 1 {text}")
                assert response['step'] == case['first']
            for sample in range(args.samples+2):
                for i in ((0, 1) if sample % 2 == 0 else (1, 0)):
                    for field, command in (('apply', f'benchl0 {handles[i]} {case["T"]}'),
                                           ('zero', f'benchfirstzeroknown {handles[i]} {case["stop"]}')):
                        response = natives[i].request(f'{command} {args.large_native_loops} {text}')
                        if sample >= 2:
                            readings[i][field].append(response['ns_per_apply' if field == 'apply' else 'ns_per_query'])
            result['cpp'] = {field: dict(baseline_ns=statistics.median(readings[0][field]),
                current_ns=statistics.median(readings[1][field]),
                ratio=statistics.median(readings[1][field])/statistics.median(readings[0][field]),
                samples_ns=[item[field] for item in readings]) for field in ('apply', 'zero')}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=int, default=7)
    parser.add_argument('--loops', type=int, default=2000)
    parser.add_argument('--native-loops', type=int, default=8000)
    parser.add_argument('--large-native-loops', type=int, default=64)
    parser.add_argument('--skip-native', action='store_true')
    parser.add_argument('--pin-native', action='store_true')
    parser.add_argument('--allow-source-changes', action='store_true', help='development-only captured-source run')
    parser.add_argument('--native-baseline', type=Path, default=HERE/'build/opt_resources_baseline/build/d0-opt-resources-baseline.exe')
    parser.add_argument('--native-current', type=Path, default=HERE/'build/d0-resources-dev.exe')
    parser.add_argument('--only', nargs='*', default=[])
    parser.add_argument('--output', type=Path, default=HERE/'build/resource_optimizations_benchmarks.json')
    args = parser.parse_args()
    args.native_baseline = args.native_baseline.resolve()
    args.native_current = args.native_current.resolve()
    if min(args.samples, args.loops, args.native_loops, args.large_native_loops) < 1:
        parser.error('sample and loop counts must be positive')
    if HERE not in args.output.resolve().parents:
        parser.error('output must stay in the repository')
    commit, sources = baseline_sources(BASELINE)
    current_sources = source_files()
    contexts = (Isolated(sources, 'resources_baseline'), Isolated(current_sources, 'resources_current'))
    executables = None if args.skip_native else (args.native_baseline, args.native_current)
    args.affinity, args.pin = dict(enabled=False), None
    if args.pin_native and executables:
        args.affinity, args.pin = runtime.affinity_policy()
    runtime.first_zero_literal = lambda program, values, variable: oracle(program, tuple(values))[variable]
    native_sources = {name: hashlib.sha256(project_file(name).read_bytes()).hexdigest()
                      for name in ('d0.cpp', 'd0.hpp', 'd0_main.cpp', 'pid.c', 'pid.h')}
    report = dict(format='pid-resource-optimizations-v1', status='RUNNING',
        baseline_commit=commit, utc=datetime.now(timezone.utc).isoformat(),
        python=sys.version, platform=platform.platform(), numpy=np.__version__,
        samples=args.samples, command=[sys.executable]+sys.argv,
        native_affinity=args.affinity,
        baseline_sources={name: hashlib.sha256(data).hexdigest() for name, data in sources.items()},
        current_sources={name: hashlib.sha256(data).hexdigest() for name, data in current_sources.items()},
        native_sources=native_sources, native_binaries=({str(path.relative_to(HERE)):
            hashlib.sha256(path.read_bytes()).hexdigest() for path in executables} if executables else {}),
        notes=['Ratios current/baseline; lower is faster.',
               'Small workloads alternate 16 input magnitudes with invariant zero masks.',
               'Python cold timings separate cooking, solver construction and first application.',
               'Native hot loops exclude IPC. Python retained memory uses tracemalloc, separately.',
               'No absolute memory totals for NumPy/GMP heaps are implied by tracemalloc.'],
        python_results=[], native_results=[], large_results=[])
    def write():
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
    try:
        for case in small_workloads():
            if args.only and case['name'] not in args.only:
                continue
            result = runtime.python_case(contexts, case, args)
            if case['kind'] == 'program':
                for context in contexts:
                    pool = context.load('d0').Pool()
                    engine = pool.analyze(case['pid'], context.load('pid').Limits(max_depth=0))
                    for values in runtime.varied(case['values']):
                        assert engine.first_zero(values, case['stop']) == oracle(case['program'], values)[case['stop']]
            report['python_results'].append(result)
            print(case['name'], 'Python', round(result['warm_apply']['ratio'], 3), flush=True)
            write()
            if executables:
                result = runtime.native_case(executables, case, args)
                report['native_results'].append(result)
                print(case['name'], 'C++', round(result['apply_ratio'], 3), flush=True)
                write()
        for case in large_workloads():
            if args.only and case['name'] not in args.only:
                continue
            result = measure_large(contexts, executables, case, args)
            report['large_results'].append(result)
            print(case['name'], 'Python', round(result['warm_apply']['ratio'], 3), flush=True)
            write()
        report['sources_changed_during_run'] = current_sources != source_files() or native_sources != {
            name: hashlib.sha256((HERE/name).read_bytes()).hexdigest() for name in native_sources}
        if report['sources_changed_during_run'] and not args.allow_source_changes:
            raise RuntimeError('sources changed during benchmarking')
        report['status'] = 'DEVELOPMENT' if report['sources_changed_during_run'] else 'PASS'
        write()
    finally:
        for context in contexts:
            context.close()


if __name__ == '__main__':
    main()
