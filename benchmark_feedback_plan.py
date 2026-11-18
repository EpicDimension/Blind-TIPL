"""Public cooking and warm queries, with separate retained/temporary memory.

Native measurements use the worker's in-process bench commands; transport time
is never reported as arithmetic time. Results describe these fixtures and do
not claim universal optimality.
"""
from native_test_paths import ensure_test_paths, project_file
ensure_test_paths()
import argparse
from datetime import datetime, timezone
import gc
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import tempfile
from time import perf_counter_ns
import tracemalloc

from d0 import Pool
from pid import Limits, encode, decode
from test_finite_returns import monomial_word, multi_word, literal
from test_resources import directed

HERE = Path(__file__).resolve().parent
L0 = Limits(max_depth=0)


def timing(call, repetitions, samples):
    readings = []
    enabled = gc.isenabled()
    gc.disable()
    try:
        for _ in range(samples):
            begin = perf_counter_ns()
            for _ in range(repetitions):
                result = call()
            readings.append((perf_counter_ns()-begin)/repetitions)
    finally:
        if enabled:
            gc.enable()
    return dict(median_ns=statistics.median(readings), samples_ns=readings), result


def budgeted_timing(call, repetitions, samples, budget_ns=10_000_000):
    """Bound the batch duration for exact fallback queries with long delays."""
    begin = perf_counter_ns()
    call()
    probe = max(1, perf_counter_ns()-begin)
    count = min(repetitions, max(1, budget_ns//probe))
    result, answer = timing(call, count, samples)
    result['repetitions_per_sample'] = count
    return result, answer


def fixtures():
    rows, n = monomial_word(3, 5, 1, 2)
    yield 'one_age_gain_delay', 'return', rows, tuple((7*i+3) % 17 for i in range(n)), 257, 0
    terminal = ((rows[0][0], (7,), rows[0][2]),)+rows[1:]
    values = [0]*n
    values[0], values[1], values[4] = 3, 91, 2
    yield 'terminal_guard', 'return', terminal, tuple(values), 257, 1
    readonly = ((rows[0][0], (n,), rows[0][2]),)+rows[1:]
    yield 'readonly_false_face', 'return', readonly, tuple(values)+(0,), 257, 0
    rows, n = multi_word(3, 4)
    yield 'private_multiple_comparable', 'return', rows, tuple((7*i+3) % 17 for i in range(n)), 257, 1
    rows, n = multi_word(2, 3)
    rows += (((n,), (0, 2), (n+1,)), ((n+1,), (1,), (n,)))
    yield 'comparable_passive_guard_cycle', 'return', rows, tuple((7*i+3) % 17 for i in range(n+2)), 257, 1
    rows = (((0, 1), (), (2, 3)), ((0,), (), (1,)), ((2,), (), (0,)))
    yield 'euclidean_with_observer', 'return', rows, (7, (1 << 256)+23, 0, 11), 257, 0
    rows = (((0,), (), (1,)), ((1, 2), (), (0,)), ((0,), (), (2,)))
    yield 'inactive_prefix', 'prefix', rows, (3, 7, 19), 257, 0
    rows = (((0, 1), (), (2,)), ((2,), (), (0, 1)), ((3,), (), (0, 4)), ((4,), (), (3,)))
    yield 'monotone_pair', 'pair', rows, (2, 10**20, 0, 3, 0), 257, 1
    rows = (((0,), (), (1, 2)), ((1,), (), (0,)), ((2,), (), (0,)))
    yield 'control_old_uniform_D0', 'D0', rows, (2, 3, 5), 257, 0
    rows = (((0,), (2,), (1,)), ((1,), (), (0,)), ((2,), (), (3,)), ((3,), (), (2,)))
    yield 'control_old_guarded_D0', 'D0', rows, (2, 3, 1, 0), 257, 0
    name, rows, initial = next(item for item in directed() if item[0] == 'shared_reserve')
    yield 'control_old_resource', 'resource', rows, tuple(initial[i] for i in range(len(initial))), 257, 1


def long_delay_fixtures():
    # Dense lag windows exercise the proved positive-flow NEVER certificate.
    # Sparse/gcd/equal-growth cases retain zeros and use the exact envelopes.
    for p, q in ((7, 11), (17, 19)):
        rows, n = monomial_word(p, q, 1, 2)
        yield f'one_age_dense_{p}_{q}', 'return', rows, tuple((7*i+3) % 17 for i in range(n)), 257, 0
    for name, p, q, a, b in (('sparse_17_19', 17, 19, 1, 2),
                              ('gcd_4_6', 4, 6, 1, 2),
                              ('equal_growth_2_4', 2, 4, 2, 4)):
        rows, n = monomial_word(p, q, a, b)
        yield 'one_age_'+name, 'return', rows, (1 << 128, 1)+(0,)*(n-2), 257, 0


def prepare(raw, initial):
    number, labels = encode(raw, limits=L0)
    program = decode(number, limits=L0)
    values = tuple(initial[label] for label, _ in sorted(labels.items(), key=lambda item: item[1]))
    return number, program, values, labels


def structure(pool):
    stats = pool.stats()
    names = ('matrices', 'supports', 'nodes', 'words', 'recipes', 'analyses',
             'resource_operators', 'resource_edges', 'resource_blocks', 'resource_powers',
             'resources', 'reductions', 'reduction_modes')
    result = {key: stats.get(key, 0) for key in names}
    result.update(return_modes=0, return_edges=0, return_blocks=0, return_local_nodes=0,
                  return_faces=0, return_guard_events=0, return_readers=0)
    seen = set()
    def visit(plan):
        if id(plan) in seen:
            return
        seen.add(id(plan))
        if not hasattr(plan, 'modes'):
            return
        for mode in (plan.modes or {}).values():
            result['return_modes'] += 1
            result['return_edges'] += len(mode.edges)
            result['return_blocks'] += len(mode.blocks)
            if mode.fixed is None:
                result['return_local_nodes'] += len(mode.support.nodes)
        result['return_faces'] += len(plan.faces or {})
        result['return_guard_events'] += len(plan.guard_events or {})
        result['return_readers'] += plan._mono is not None
        for face in (plan.faces or {}).values():
            visit(face)
    for plan in getattr(pool, '_extension_plans', {}).values():
        visit(plan)
    return result


def strategy(analysis):
    return tuple(part.word._strategy for part in analysis.parts)


def python_record(raw, number, program, values, variable, horizon, repetitions, samples):
    def cook():
        return Pool().analyze(number, L0)
    cold, _ = timing(cook, 3, samples)
    first_times = []
    for _ in range(samples):
        analysis = cook()
        begin = perf_counter_ns()
        answer = analysis.apply(values, horizon)
        first_times.append(perf_counter_ns()-begin)
    expected = values
    for _ in range(horizon):
        expected = literal(program, expected)
    assert answer == expected
    pool = Pool()
    analysis = pool.analyze(number, L0)
    zero = analysis.first_zero(values, variable)
    analysis.apply(values, horizon)
    variants = tuple((tuple(v+((i+j) % 3 == 0) for j, v in enumerate(values)),
                      (31, 64, 137, 257)[i % 4]) for i in range(8))
    variant_expected = []
    for x, t in variants:
        y = x
        for _ in range(t):
            y = literal(program, y)
        assert analysis.apply(x, t) == y
        analysis.first_zero(x, variable)
        variant_expected.append(y)
    # The finite bank gaps and caps vary; only their structural modes persist.
    before = structure(pool)
    hot, answer = budgeted_timing(lambda: analysis.apply(values, horizon), repetitions, samples)
    assert answer == expected
    hot_zero, answer = budgeted_timing(lambda: analysis.first_zero(values, variable), repetitions, samples)
    assert answer == zero
    position = [0]
    def changing():
        i = position[0] % len(variants)
        position[0] += 1
        return analysis.apply(*variants[i])
    changing_time, _ = budgeted_timing(changing, repetitions, samples)
    after = structure(pool)
    assert before == after, (before, after)
    tracemalloc.start()
    memory_pool = Pool()
    memory_analysis = memory_pool.analyze(number, L0)
    for x, t in ((values, horizon),)+variants:
        memory_analysis.apply(x, t)
        memory_analysis.first_zero(x, variable)
    gc.collect()
    retained, peak_cold = tracemalloc.get_traced_memory()
    tracemalloc.reset_peak()
    memory_repetitions = min(50, max(2, int(25_000_000/max(hot['median_ns'], hot_zero['median_ns'], 1))))
    for _ in range(memory_repetitions):
        memory_analysis.apply(values, horizon)
        memory_analysis.first_zero(values, variable)
    gc.collect()
    retained_after, peak_hot = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    with tempfile.TemporaryDirectory(dir=HERE/'build') as directory:
        path = Path(directory)/'feedback.sqlite3'
        pool.save(path)
        size = path.stat().st_size
        restored = Pool(path).analyze(number, L0)
        assert restored.apply(values, horizon) == expected
        assert restored.first_zero(values, variable) == zero
    return dict(cooking=cold, first_query=dict(median_ns=statistics.median(first_times), samples_ns=first_times),
        hot_fixed=hot, hot_changing_inputs_and_T=changing_time, hot_first_zero=hot_zero,
        strategies=strategy(analysis), no_structural_growth=before == after, before=before, after=after,
        memory=dict(retained_bytes=retained, preparation_peak_bytes=peak_cold,
                    fixed_query_repetitions=memory_repetitions,
                    retained_after_fixed_queries_bytes=retained_after,
                    retained_difference_bytes=retained_after-retained, hot_peak_bytes=peak_hot),
        sqlite_bytes=size), expected, zero, variants, variant_expected


def native_record(native, number, values, variable, horizon, expected, zero, variants,
                  variant_expected, repetitions, samples):
    cooked = [native.request(f'benchanalyze {number} 3') for _ in range(samples)]
    meta = native.request(f'analyze {number} 0 - - -')
    assert meta['complete'], meta
    identifier = meta['id']
    text = str(len(values))+' '+' '.join(map(str, values))
    first = [native.request(f'benchfirstl0 {number} {horizon} {variable} 3 {text}') for _ in range(samples)]
    assert all(tuple(x['values']) == expected and x['step'] == zero for x in first)
    probe = native.request(f'benchl0 {identifier} {horizon} 1 {text}')['ns_per_apply']
    apply_repetitions = min(repetitions, max(1, int(10_000_000/max(probe, 1))))
    applied = [native.request(f'benchl0 {identifier} {horizon} {apply_repetitions} {text}') for _ in range(samples)]
    assert all(tuple(x['values']) == expected for x in applied)
    probe = native.request(f'benchfirstzeroknown {identifier} {variable} 1 {text}')['ns_per_query']
    zero_repetitions = min(repetitions, max(1, int(10_000_000/max(probe, 1))))
    zeros = [native.request(f'benchfirstzeroknown {identifier} {variable} {zero_repetitions} {text}') for _ in range(samples)]
    assert all(x['step'] == zero for x in zeros)
    changing = []
    for (x, t), expected_x in zip(variants, variant_expected):
        text = str(len(x))+' '+' '.join(map(str, x))
        result = native.request(f'benchl0 {identifier} {t} {apply_repetitions} {text}')
        assert tuple(result['values']) == expected_x
        changing.append(result['ns_per_apply'])
    return dict(cooking_median_ns=statistics.median(x['ns_per_analyze'] for x in cooked),
        first_apply_median_ns=statistics.median(x['ns_per_first_apply'] for x in first),
        first_zero_median_ns=statistics.median(x['ns_per_first_zero'] for x in first),
        hot_fixed_median_ns=statistics.median(x['ns_per_apply'] for x in applied),
        hot_first_zero_median_ns=statistics.median(x['ns_per_query'] for x in zeros),
        apply_repetitions_per_sample=apply_repetitions, zero_repetitions_per_sample=zero_repetitions,
        hot_variant_individual_in_process_samples_ns=changing,
        variant_measurement='Each variant is timed in-process separately; this is not an interleaved native input loop.')


def measure(repetitions=100, samples=5, cpp=False, long_delays=True):
    records = []
    native_context = None
    executable = Path(os.environ.get('D0_CPP_EXE', HERE/'build'/'d0.exe')).resolve() if cpp else None
    binary_sha = hashlib.sha256(executable.read_bytes()).hexdigest() if cpp else None
    if cpp:
        from test_d0_sqlite import Native
        native_context = Native()
        native = native_context.__enter__()
    try:
        cases = list(fixtures())
        if long_delays:
            cases.extend(long_delay_fixtures())
        for name, expected_strategy, raw, initial, horizon, variable in cases:
            number, program, values, labels = prepare(raw, initial)
            local_variable = labels[variable]
            result, expected, zero, variants, variant_expected = python_record(
                raw, number, program, values, local_variable, horizon, repetitions, samples)
            assert expected_strategy in result['strategies'], (name, expected_strategy, result['strategies'])
            record = dict(name=name, pid=str(number), width=len(values), rows=len(program),
                          horizon=horizon, stop_variable=local_variable, first_zero=zero, python=result)
            if cpp:
                record['cpp'] = native_record(native, number, values, local_variable, horizon,
                    expected, zero, variants, variant_expected, repetitions, samples)
            records.append(record)
            print(name, result['strategies'], round(result['hot_fixed']['median_ns']), 'ns', flush=True)
    finally:
        if native_context is not None:
            native_context.__exit__(None, None, None)
    return dict(status='PASS', created_utc=datetime.now(timezone.utc).isoformat(),
        python=platform.python_version(), platform=platform.platform(), repetitions=repetitions,
        samples=samples, long_delays=long_delays, records=records,
        native_executable=os.environ.get('D0_CPP_EXE') if cpp else None,
        native_binary=(dict(path=str(executable), sha256_before=binary_sha,
                            sha256_after=hashlib.sha256(executable.read_bytes()).hexdigest()) if cpp else None),
        source_sha256={name: hashlib.sha256(project_file(name).read_bytes()).hexdigest() for name in
            ('finite_returns.py', 'finite_returns_monomial.py', 'finite_returns_monomial.hpp',
             'finite_returns_plan.hpp', 'finite_returns_recognize.hpp', 'components.py')},
        limitations=['Measurements concern these deterministic fixtures, not universal optimality.',
                     'tracemalloc tracks Python/NumPy allocations, not total process RSS.',
                     'No native transport timings are included; reported native hot timings come from bench commands.',
                     'Native first-query timings use separate fresh Engines after analyze; analysis and destruction are outside the query timers.'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--repetitions', type=int, default=100)
    parser.add_argument('--samples', type=int, default=5)
    parser.add_argument('--cpp', action='store_true')
    parser.add_argument('--no-long-delays', action='store_true')
    parser.add_argument('--output', default='Information/feedback_plan_benchmarks.json')
    args = parser.parse_args()
    report = measure(args.repetitions, args.samples, args.cpp, not args.no_long_delays)
    (HERE/args.output).write_text(json.dumps(report, indent=2)+'\n')
