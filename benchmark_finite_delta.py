"""Measure finite-replenishment cooking, first queries and warm Python/GMP work.

Literal timings are an independent reference, not an older optimized solver:
these components were deliberately pending at the baseline revision.
"""
from native_test_paths import INFORMATION, ensure_test_paths, source_directories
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
import sys
import time

from benchmark_components_regression import Isolated, MODULES, source_files
from benchmark_finite_d0_focus import affinity_policy
from d0 import Pool
from pid import Limits, encode
from test_d0_sqlite import Native


HERE = Path(__file__).resolve().parent
BASELINE = HERE/'build'/'finite_delta_baseline'
BASELINE_EXE_SHA = 'b0d92f8324eaeaba6a9709a4840d021e346d71268ec66ff8846416e944bc8e6f'
L0 = Limits(max_depth=0)


def hashes():
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for directory in source_directories()
            for pattern in ('*.py', '*.cpp', '*.hpp', '*.c', '*.h')
            for p in directory.glob(pattern)}


def literal(program, values, count):
    out = list(values)
    for _ in range(count):
        for sources, guards, targets in program:
            if all(out[g] for g in guards):
                amount = min(out[s] for s in sources)
                for source in sources:
                    out[source] -= amount
                for target in targets:
                    out[target] += amount
    return tuple(out)


def rotate(positions, scratch):
    return (((positions[0],), (), (scratch,)),)+tuple(
        ((positions[i],), (), (positions[(i+1) % len(positions)],))
        for i in range(len(positions)-1, 0, -1))+(((scratch,), (), (positions[1],)),)


def cases():
    delta, refill = ((0, 1), (), (2,)), ((3,), (), (0,))
    rows = [
        ('single', (delta, refill), {0: 2, 1: 7, 2: 0, 3: 3}, 101, 1),
        ('refill_live_source', (delta, refill), {0: 7, 1: 2, 2: 0, 3: 3}, 101, 0),
        ('refill_before', (refill, delta), {0: 2, 1: 7, 2: 0, 3: 3}, 101, 1),
        ('delta_changes_guard', (delta, ((3,), (2,), (0,))),
         {0: 2, 1: 7, 2: 0, 3: 3}, 101, 1),
        ('shared_refill', (delta, ((3,), (), (0, 1))),
         {0: 2, 1: 7, 2: 0, 3: 3}, 101, 1),
        ('mixed_dag', (((3, 4), (), (5,)), ((5,), (), (0,)), delta,
                       ((6,), (), (3,))),
         {0: 2, 1: 17, 2: 0, 3: 3, 4: 11, 5: 0, 6: 5}, 101, 1),
    ]
    for periods, residues, name in (((3, 5), (2, 4), 'late_refill'),
                                     ((4, 6), (3, 0), 'never_refill')):
        next_v, clocks, original, guards = 4, (), {0: 2, 1: 7, 2: 0, 3: 3}, []
        for p, residue in zip(periods, residues):
            positions = tuple(range(next_v, next_v+p)); scratch = next_v+p
            next_v = scratch+1
            guards.append(positions[0]); clocks += rotate(positions, scratch)
            original.update({v: int(i == (-residue) % p) for i, v in enumerate(positions)})
            original[scratch] = 0
        rows.append((name, (delta, ((3,), tuple(guards), (0,)))+clocks,
                     original, 143, 1))
    for length in (8, 64):
        # The ordinary chain ends well before the first delta.  Its learned
        # prefix must not be replayed for every new vector with this mask.
        original = {0: 2, 1: 10**80, 2: 0}
        supplies = tuple(range(3, length+3))
        chain = tuple(((v,), (), (0 if i == 0 else supplies[i-1],))
                      for i, v in enumerate(supplies))
        original.update({v: i+1 for i, v in enumerate(supplies)})
        next_v, clocks, guards = length+3, (), []
        for p in (17, 19):
            positions = tuple(range(next_v, next_v+p)); scratch = next_v+p
            next_v = scratch+1; guards.append(positions[0])
            clocks += rotate(positions, scratch)
            original.update({v: int(i == 1) for i, v in enumerate(positions)})
            original[scratch] = 0
        rows.append((f'chain{length}_late_delta',
                     (((0, 1), tuple(guards), (2,)),)+chain+clocks,
                     original, 511, 1))
        if length == 64:
            shared = tuple((source, guards, targets+(2,)) for source, guards, targets in chain)
            rows.append(('chain64_shared_sink',
                         (((0, 1), tuple(guards), (2,)),)+shared+clocks,
                         original, 511, 0))
    result = []
    for name, raw, original, horizon, variable in rows:
        number, names = encode(raw, limits=L0)
        program = tuple(tuple(tuple(names[v] for v in role) for role in row) for row in raw)
        values = tuple(original[v] for v, _ in sorted(names.items(), key=lambda pair: pair[1]))
        alternate = list(values); alternate[names[0]] = original[0]*3+1
        result.append(dict(name=name, pid=number, program=program, values=values,
            alternate=tuple(alternate), T=horizon, stop=names[variable]))
    return result


def timed(call, loops):
    enabled = gc.isenabled(); gc.disable()
    try:
        start = time.perf_counter_ns()
        for _ in range(loops):
            value = call()
        return (time.perf_counter_ns()-start)/loops, value
    finally:
        if enabled:
            gc.enable()


def median_call(call, loops, samples):
    readings = [timed(call, loops)[0] for _ in range(samples)]
    return dict(median_ns=statistics.median(readings), samples_ns=readings)


def resources(program):
    required = {v for sources, _, _ in program if len(sources) == 2 for v in sources}
    changed = True
    while changed:
        before = len(required)
        for sources, _, targets in program:
            if required.intersection(targets):
                required.update(sources)
        changed = len(required) != before
    return tuple(sorted(required))


def first_zero_literal(program, values, variable):
    """Independent finite exact Q/bits orbit, with no event/matrix helpers."""
    q = set(resources(program))
    state = tuple(v if i in q else int(bool(v)) for i, v in enumerate(values))
    seen, elapsed = set(), 0
    while state not in seen:
        if not state[variable]:
            return elapsed
        seen.add(state); out = list(state)
        for sources, guards, targets in program:
            if all(out[g] for g in guards):
                amount = min(out[s] for s in sources)
                for source in sources:
                    out[source] -= amount
                for target in targets:
                    out[target] = out[target]+amount if target in q else int(bool(out[target] or amount))
        state = tuple(out); elapsed += 1
    return None


def python_measure(args):
    result = []
    for case in cases():
        observations = {name: [] for name in ('analyze', 'structure', 'first_apply', 'first_zero_after_apply')}
        expected_zero = first_zero_literal(case['program'], case['values'], case['stop'])
        expected = literal(case['program'], case['values'], case['T'])
        alternate = literal(case['program'], case['alternate'], case['T'])
        engine = pool = None
        for _ in range(args.samples):
            pool = Pool()
            elapsed, engine = timed(lambda: pool.analyze(case['pid'], L0), 1)
            observations['analyze'].append(elapsed)
            elapsed, _ = timed(lambda: [part.solver() for part in engine.parts], 1)
            observations['structure'].append(elapsed)
            elapsed, answer = timed(lambda: engine.apply(case['values'], case['T']), 1)
            observations['first_apply'].append(elapsed); assert answer == expected
            elapsed, answer = timed(lambda: engine.first_zero(case['values'], case['stop']), 1)
            observations['first_zero_after_apply'].append(elapsed); assert answer == expected_zero
        assert engine.apply(case['alternate'], case['T']) == alternate
        before = pool.stats()
        hot_apply = median_call(lambda: engine.apply(case['values'], case['T']), args.loops, args.samples)
        hot_other = median_call(lambda: engine.apply(case['alternate'], case['T']), args.loops, args.samples)
        hot_zero = median_call(lambda: engine.first_zero(case['values'], case['stop']), args.loops, args.samples)
        hot_hit = median_call(lambda: pool.analyze(case['pid'], L0), args.loops, args.samples)
        after = pool.stats()
        reference = median_call(lambda: literal(case['program'], case['values'], case['T']),
                                max(1, args.loops//100), args.samples)
        operators = tuple(pool._finite_delta_ops.values())
        for key in ('word_compiles', 'compiles', 'matrices', 'supports', 'finite_delta',
                    'finite_delta_operators', 'finite_delta_projections', 'finite_delta_endpoints'):
            if key in before:
                assert before[key] == after[key], (case['name'], key, before[key], after[key])
        result.append(dict(name=case['name'], width=len(case['values']), T=case['T'],
            ordinary_rows=sum(len(row[0]) == 1 for row in case['program']),
            delta_rows=sum(len(row[0]) == 2 for row in case['program']),
            phases={key: dict(median_ns=statistics.median(values), samples_ns=values)
                    for key, values in observations.items()},
            hot_apply=hot_apply, hot_other_quantities_same_mask=hot_other,
            hot_first_zero=hot_zero, hot_analysis_hit=hot_hit,
            literal_reference=reference, literal_to_engine_ratio=reference['median_ns']/hot_apply['median_ns'],
            first_zero=expected_zero, before=before, after=after,
            projected_operators=len(operators), projected_changed_rows=sum(len(op.rows) for op in operators),
            projected_nnz=sum(len(row) for op in operators for _, row in op.rows)))
    return result


def native_measure(args):
    result = []
    with Native() as native:
        args.affinity['processes'].append(args.pin(native.process))
        for case in cases():
            meta = native.request(f"analyze {case['pid']} 0 - - -")
            handle = meta['id']; values = ' '.join(map(str, case['values']))
            other = ' '.join(map(str, case['alternate']))
            expected = literal(case['program'], case['values'], case['T'])
            expected_other = literal(case['program'], case['alternate'], case['T'])
            expected_zero = first_zero_literal(case['program'], case['values'], case['stop'])
            started = time.perf_counter_ns()
            answer = native.request(f"applyl0 {handle} {case['T']} {len(case['values'])} {values}")
            first_apply_wall = time.perf_counter_ns()-started
            assert tuple(answer['values']) == expected
            started = time.perf_counter_ns()
            answer = native.request(f"firstzeroknown {handle} {case['stop']} {len(case['values'])} {values}")
            first_zero_wall = time.perf_counter_ns()-started
            assert answer['step'] == expected_zero
            native.request(f"applyl0 {handle} {case['T']} {len(case['values'])} {other}")
            before = native.request('stats')
            samples = {name: [] for name in ('hot_apply', 'hot_other', 'hot_first_zero', 'cold_analysis')}
            for _ in range(args.samples):
                answer = native.request(f"benchl0 {handle} {case['T']} {args.native_loops} {len(case['values'])} {values}")
                assert tuple(answer['values']) == expected
                samples['hot_apply'].append(answer['ns_per_apply'])
                answer = native.request(f"benchl0 {handle} {case['T']} {args.native_loops} {len(case['values'])} {other}")
                assert tuple(answer['values']) == expected_other
                samples['hot_other'].append(answer['ns_per_apply'])
                answer = native.request(f"benchfirstzeroknown {handle} {case['stop']} {args.native_loops} {len(case['values'])} {values}")
                assert answer['step'] == expected_zero
                samples['hot_first_zero'].append(answer.get('ns_per_query', answer.get('ns_per_first_zero')))
                answer = native.request(f"benchanalyze {case['pid']} {max(1, args.native_loops//1000)}")
                samples['cold_analysis'].append(answer['ns_per_analyze'])
            after = native.request('stats')
            for key in ('word_compiles', 'compiles', 'matrices', 'supports', 'finite_delta_plans',
                        'finite_delta_operators', 'finite_delta_projections', 'finite_delta_endpoints'):
                if key in before:
                    assert before[key] == after[key], (case['name'], key, before[key], after[key])
            result.append(dict(name=case['name'], first_case_apply_wall_ns=first_apply_wall,
                first_case_zero_after_apply_wall_ns=first_zero_wall,
                first_query_method='first case query in shared pool; wall time includes IPC and JSON; native hot and cold analysis timings below exclude IPC',
                **{key: dict(median_ns=statistics.median(values), samples_ns=values)
                   for key, values in samples.items()}, before=before, after=after))
    return result


def old_fixtures():
    return (
        ('D0_chain', (((0,), (), (1,)), ((2,), (), (0,))), {0: 2, 1: 3, 2: 5}),
        ('D0_guarded', (((0,), (2,), (1,)),), {0: 2, 1: 3, 2: 1}),
        ('NR_single', (((0, 1), (), (2,)),), {0: 2, 1: 7, 2: 0}),
        ('NR_shared', (((0, 1), (), (3,)), ((1, 2), (), (4,))),
         {0: 2, 1: 7, 2: 3, 3: 0, 4: 0}),
    )


def regression(args):
    old_sources = {name: (BASELINE/(name+'.py')).read_bytes() for name in MODULES
                   if (BASELINE/(name+'.py')).is_file()}
    old, new = Isolated(old_sources, 'finite_delta_old'), Isolated(source_files(), 'finite_delta_new')
    rows = []
    try:
        modules = [ctx.load('d0') for ctx in (old, new)]
        for name, raw, original in old_fixtures():
            number, labels = encode(raw, limits=L0)
            values = tuple(original[v] for v, _ in sorted(labels.items(), key=lambda pair: pair[1]))
            engines, pools, cook, warm = [], [], [[], []], [[], []]
            for module in modules:
                pool = module.Pool(); pools.append(pool)
                engines.append(pool.analyze(number, module.Limits(max_depth=0)))
            expected = engines[0].apply(values, 101)
            assert engines[1].apply(values, 101) == expected
            for sample in range(args.samples):
                for i in ((0, 1) if sample % 2 == 0 else (1, 0)):
                    ns, _ = timed(lambda i=i: modules[i].Pool().analyze(number, modules[i].Limits(max_depth=0)), 1)
                    cook[i].append(ns)
                    ns, answer = timed(lambda i=i: engines[i].apply(values, 101), args.loops)
                    assert answer == expected; warm[i].append(ns)
            rows.append(dict(name=name, baseline_hot_ns=statistics.median(warm[0]),
                current_hot_ns=statistics.median(warm[1]), hot_ratio=statistics.median(warm[1])/statistics.median(warm[0]),
                baseline_cook_ns=statistics.median(cook[0]), current_cook_ns=statistics.median(cook[1]),
                hot_samples_ns=warm, cook_samples_ns=cook))
    finally:
        old.close(); new.close()
    return rows


def native_regression(args):
    configured = os.environ.get('D0_CPP_EXE')
    try:
        os.environ['D0_CPP_EXE'] = str(BASELINE/'build'/'d0.exe')
        older = Native()
    finally:
        if configured is None:
            os.environ.pop('D0_CPP_EXE', None)
        else:
            os.environ['D0_CPP_EXE'] = configured
    rows = []
    with older, Native() as newer:
        natives = older, newer
        for native in natives:
            args.affinity['processes'].append(args.pin(native.process))
        for name, raw, original in old_fixtures():
            number, labels = encode(raw, limits=L0)
            values = tuple(original[v] for v, _ in sorted(labels.items(), key=lambda pair: pair[1]))
            tail = f"101 {args.native_loops} {len(values)} "+' '.join(map(str, values))
            handles = [native.request(f'analyze {number} 0 - - -')['id'] for native in natives]
            expected = literal(tuple(tuple(tuple(labels[v] for v in role) for role in row) for row in raw), values, 101)
            for i in range(2):
                assert tuple(natives[i].request(f'benchl0 {handles[i]} {tail}')['values']) == expected
            observations = [[], []]
            for sample in range(args.samples):
                for i in ((0, 1) if sample % 2 == 0 else (1, 0)):
                    answer = natives[i].request(f'benchl0 {handles[i]} {tail}')
                    assert tuple(answer['values']) == expected
                    observations[i].append(answer['ns_per_apply'])
            medians = list(map(statistics.median, observations))
            rows.append(dict(name=name, baseline_hot_ns=medians[0], current_hot_ns=medians[1],
                             hot_ratio=medians[1]/medians[0], hot_samples_ns=observations))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--loops', type=int, default=1000)
    parser.add_argument('--native-loops', type=int, default=10000)
    parser.add_argument('--samples', type=int, default=7)
    parser.add_argument('--native', action='store_true')
    parser.add_argument('--output', type=Path, default=INFORMATION/'finite_delta_benchmarks.json')
    args = parser.parse_args()
    if min(args.loops, args.native_loops, args.samples) < 1 or HERE not in args.output.resolve().parents:
        parser.error('positive counts and output inside the repository required')
    sys.set_int_max_str_digits(0)
    before, started = hashes(), time.perf_counter()
    policy, args.pin = affinity_policy()
    args.affinity = policy
    executable = Path(os.environ.get('D0_CPP_EXE', HERE/'build'/'d0.exe'))
    report = dict(format='pid-finite-delta-benchmarks-v1', status='RUNNING',
        created_utc=datetime.now(timezone.utc).isoformat(), python_version=sys.version,
        platform=platform.platform(), affinity=policy, source_sha256=before,
        loops=args.loops, native_loops=args.native_loops, samples=args.samples,
        baseline_commit='e859970', baseline_executable_sha256=BASELINE_EXE_SHA,
        comparison='Newly covered finite deltas versus independent literal execution; existing D0 and strict NR versus exact previous implementation',
        phase_method='Python analyze uses a fresh pool per sample; structure prepares solvers without evaluating; first_apply learns the input; first_zero_after_apply reuses that knowledge. Native benchanalyze excludes parsing, Engine construction and IPC.',
        native=dict(path=str(executable), sha256=hashlib.sha256(executable.read_bytes()).hexdigest()) if args.native else None)
    assert hashlib.sha256((BASELINE/'build'/'d0.exe').read_bytes()).hexdigest() == BASELINE_EXE_SHA
    report['python'] = python_measure(args)
    report['existing_family_regression'] = regression(args)
    report['native_cases'] = native_measure(args) if args.native else []
    report['native_existing_family_regression'] = native_regression(args) if args.native else []
    assert hashes() == before, 'sources changed during benchmark'
    report.update(status='PASS', seconds=time.perf_counter()-started, source_sha256_end=hashes())
    args.output.write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(dict(status=report['status'], seconds=report['seconds'],
        python_cases=len(report['python']), native_cases=len(report['native_cases']),
        output=str(args.output)), indent=2))


if __name__ == '__main__':
    main()
