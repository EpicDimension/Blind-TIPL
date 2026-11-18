"""Cold cooking, retained Python memory, and native in-process warm timings.

Run after build.ps1 -D0. Native benchmark commands exclude pipe transport from
warm measurements. All report files and temporary snapshots stay in this folder.
"""
from native_test_paths import INFORMATION, ensure_test_paths, project_file
ensure_test_paths()
import argparse
from datetime import datetime, timezone
import gc
import hashlib
import json
import os
from pathlib import Path
import statistics
from time import perf_counter_ns
import tracemalloc

from d0 import Pool
from test_d0_sqlite import Native
from test_resources import L0, directed, literal, prepared, first_zeros

HERE = Path(__file__).resolve().parent


def timing(call, repetitions=100, samples=5):
    result = call()
    readings = []
    enabled = gc.isenabled()
    gc.disable()
    try:
        for _ in range(samples):
            start = perf_counter_ns()
            for _ in range(repetitions):
                result = call()
            readings.append((perf_counter_ns()-start)/repetitions)
    finally:
        if enabled:
            gc.enable()
    return dict(median_ns=statistics.median(readings), samples_ns=readings), result


def measure(repetitions=100, samples=5):
    records = []
    with Native() as native:
        for name, raw, initial in directed():
            cold, result = timing(lambda: prepared(raw, initial), 5, samples)
            plan, program, values, labels = result
            expected = literal(program, values, 31)
            assert plan.apply(values, 31) == expected
            expected_zeros = first_zeros(program, values)
            assert tuple(plan.first_zero(values, i) for i in range(len(values))) == expected_zeros
            before = plan.pool.stats()
            warm, answer = timing(lambda: plan.apply(values, 31), repetitions, samples)
            assert answer == expected
            zero_times = []
            for variable, expected_zero in enumerate(expected_zeros):
                elapsed, answer = timing(lambda: plan.first_zero(values, variable), repetitions, samples)
                assert answer == expected_zero
                zero_times.append(elapsed)
            after = plan.pool.stats()
            structural = ('matrices', 'supports', 'nodes', 'matrix_products',
                'words', 'recipes', 'analyses', 'resources', 'resource_operators',
                'resource_edges', 'resource_blocks', 'resource_powers',
                'reductions', 'reduction_modes')
            stable = all(before.get(key) == after.get(key) for key in structural)
            tracemalloc.start()
            memory_pool = Pool()
            item = prepared(raw, initial, memory_pool)
            item[0].apply(item[2], 31)
            for i in range(len(item[2])):
                item[0].first_zero(item[2], i)
            retained, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            meta = native.request(f'analyze {plan.pid} 0 - - -')
            assert meta['complete']
            text = f'{len(values)} '+ ' '.join(map(str, values))
            native_cold = [native.request(f'benchanalyze {plan.pid} 5') for _ in range(samples)]
            native_readings = [native.request(f"benchl0 {meta['id']} 31 {repetitions} {text}") for _ in range(samples)]
            assert all(tuple(x['values']) == expected for x in native_readings)
            native_zeros = []
            for variable, expected_zero in enumerate(expected_zeros):
                readings = [native.request(f"benchfirstzeroknown {meta['id']} {variable} {repetitions} {text}") for _ in range(samples)]
                assert all(x['step'] == expected_zero for x in readings), (name, variable, expected_zero, readings)
                native_zeros.append(dict(median_ns=statistics.median(x['ns_per_query'] for x in readings), samples=readings))
            records.append(dict(name=name, pid=str(plan.pid), width=plan.width, rows=len(program),
                python=dict(cold_encode_analyze=cold, warm_apply=warm, warm_first_zero=zero_times,
                    tracemalloc_retained_bytes=retained, tracemalloc_peak_bytes=peak,
                    stable_structural_counts=stable, before=before, after=after),
                cpp=dict(cold_analyze=dict(median_ns=statistics.median(x['ns_per_analyze'] for x in native_cold), samples=native_cold), warm_apply=dict(median_ns=statistics.median(x['ns_per_apply'] for x in native_readings),
                         samples=native_readings), warm_first_zero=native_zeros)))
    return dict(status='PASS', created_utc=datetime.now(timezone.utc).isoformat(),
        repetitions=repetitions, samples=samples,
        notes=['No baseline solver covered the new families.',
               'Python cold timing includes codec normalization; native warm timings run inside C++.',
               'Memory uses tracemalloc and excludes NumPy native buffers/GMP heaps.'], records=records)


def measure_large_integers(repetitions=50, samples=5):
    """Separate logarithmic/fixed-cost checks from the small literal fixtures."""
    fuel = (1 << 5000)+7
    quotient = (fuel+2)//3
    raw_division = (((0,), (), (1,)), ((1, 2), (), (0,)))
    raw_geometric = (((0, 1), (), (2, 3)), ((2,), (), (0,)), ((3,), (), (0,)))
    fixtures = [
        ('division_fuel_5000_bits', raw_division, {0: 3, 1: 0, 2: fuel}, 1 << 6000,
         {0: 0, 1: 3, 2: 0}, {0: quotient+1, 1: 0, 2: quotient}),
        ('geometric_fuel_300_bits', raw_geometric, {0: 1, 1: (1 << 300)-1, 2: 0, 3: 0}, 10**100,
         {0: 1 << 300, 1: 0, 2: 0, 3: 0}, {0: None, 1: 300, 2: 0, 3: 0})]
    records = []
    with Native() as native:
        for name, raw, initial, horizon, original_output, original_zeros in fixtures:
            cold, result = timing(lambda: prepared(raw, initial), 5, samples)
            plan, _, values, labels = result
            expected = tuple(original_output[v] for v, _ in sorted(labels.items(), key=lambda item: item[1]))
            zeros = tuple(original_zeros[v] for v, _ in sorted(labels.items(), key=lambda item: item[1]))
            assert plan.apply(values, horizon) == expected
            warm, observed = timing(lambda: plan.apply(values, horizon), repetitions, samples)
            assert observed == expected
            pyzeros = []
            for variable, first in enumerate(zeros):
                elapsed, observed = timing(lambda: plan.first_zero(values, variable), repetitions, samples)
                assert observed == first
                pyzeros.append(elapsed)
            tracemalloc.start()
            memory = prepared(raw, initial)
            memory[0].apply(memory[2], horizon)
            for i in range(memory[0].width):
                memory[0].first_zero(memory[2], i)
            retained, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            meta = native.request(f'analyze {plan.pid} 0 - - -')
            text = f'{len(values)} '+ ' '.join(map(str, values))
            native_apply, native_zero = [], []
            for _ in range(samples):
                reading = native.request(f"benchl0 {meta['id']} {horizon} {repetitions} {text}")
                assert tuple(reading['values']) == expected
                native_apply.append(reading['ns_per_apply'])
            for variable, first in enumerate(zeros):
                readings = []
                for _ in range(samples):
                    reading = native.request(f"benchfirstzeroknown {meta['id']} {variable} {repetitions} {text}")
                    assert reading['step'] == first
                    readings.append(reading['ns_per_query'])
                native_zero.append(dict(median_ns=statistics.median(readings), samples_ns=readings))
            records.append(dict(name=name, input_max_bits=max(values).bit_length(), horizon_bits=horizon.bit_length(),
                python=dict(cold_encode_analyze=cold, warm_apply=warm, warm_first_zero=pyzeros,
                    tracemalloc_retained_bytes=retained, tracemalloc_peak_bytes=peak),
                cpp=dict(warm_apply=dict(median_ns=statistics.median(native_apply), samples_ns=native_apply),
                    warm_first_zero=native_zero)))
    return records


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repetitions', type=int, default=100)
    parser.add_argument('--samples', type=int, default=5)
    args = parser.parse_args()
    result = measure(args.repetitions, args.samples)
    result['large_integer_cases'] = measure_large_integers(args.repetitions, args.samples)
    result['source_sha256'] = {name: hashlib.sha256(project_file(name).read_bytes()).hexdigest()
        for name in ('resources.py', 'reductions.py', 'components.py', 'd0.py',
                     'd0_sqlite.py', 'd0.cpp', 'pid.py')}
    native_path = Path(os.environ.get('D0_CPP_EXE', str(HERE/'build/d0.exe'))).resolve()
    result['native_executable'] = str(native_path)
    result['native_executable_sha256'] = hashlib.sha256(native_path.read_bytes()).hexdigest()
    (INFORMATION/'resources_benchmarks.json').write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(dict(status=result['status'], cases=len(result['records']))))
