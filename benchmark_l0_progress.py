"""Measure the same L0 cohort against frozen Python and native runtimes.

Example: python -B benchmark_l0_progress.py BEFORE AFTER OLD_EXE NEW_EXE OUTPUT
The default cohort is the stratified sample retained by the tail-64 study.
Timings exclude process startup, parsing, the literal oracle and tracing.
"""
from native_test_paths import ensure_test_paths
ensure_test_paths()
import argparse
import hashlib
import json
from pathlib import Path
import random
import statistics
import subprocess
import sys
from time import perf_counter_ns
import tracemalloc

HERE = Path(__file__).resolve().parent
STUDY = HERE/'build/study_generic64_20261105'


def queries(item):
    rows = tuple(tuple(tuple(role) for role in row) for row in item['rows'])
    values = tuple(tuple(c['values']) for c in item['candidates'])
    stop = next((v for s, _, _ in rows for v in s if values[0][v]), rows[0][0][0])
    cases = [(17, -1, 0, v) for v in values]
    cases += [(1025, -1, 0, v) for v in values]
    cases += [(1025, stop, 1, v) for v in values]
    return rows, values[0], cases


def python_run(source, items):
    sys.path.insert(0, source)
    from l0_generic import GenericPlan
    from l0_words import Ledger
    result = []
    for j, item in enumerate(items):
        rows, initial, cases = queries(item)
        args = rows, len(initial)
        ledger = Ledger()
        begin = perf_counter_ns()
        plan = GenericPlan(*args, ledger=ledger)
        cook = perf_counter_ns()-begin
        begin = perf_counter_ns()
        first = plan.run(initial, 1025)
        cold = perf_counter_ns()-begin
        assert first.values == tuple(item['initial_result'])
        hot = [[], [], []]
        for i, (t, stop, mode, values) in enumerate(cases):
            call = plan.run_bounded if mode else plan.run
            arguments = values, t, None if stop < 0 else stop
            answer = call(*arguments)
            validate(answer.status == 'FOUND', answer.steps,
                     () if mode else answer.values, item['expected'][i], mode)
        before = ledger.bytes
        for i, (t, stop, mode, values) in enumerate(cases):
            call = plan.run_bounded if mode else plan.run
            arguments = values, t, None if stop < 0 else stop
            begin = perf_counter_ns()
            for _ in range(24):
                call(*arguments)
            hot[3*i//len(cases)].append((perf_counter_ns()-begin)/24)
        values = dict(cook=cook, cold=cold, hot_short=statistics.mean(hot[0]),
                      hot_full=statistics.mean(hot[1]), hot_date=statistics.mean(hot[2]),
                      ledger_bytes=ledger.bytes, hot_growth=ledger.bytes-before)
        if j < 24:
            empty = GenericPlan(*args, ledger=Ledger(0, 0))
            begin = perf_counter_ns()
            assert not empty.prepare_flat()
            values['empty_flat_cook'] = perf_counter_ns()-begin
            # Sample actual traced allocations independently of latency.
            tracemalloc.start()
            traced = GenericPlan(*args, ledger=Ledger())
            for t, stop, mode, entry in cases:
                if mode:
                    traced.run_bounded(entry, t, stop)
                else:
                    traced.run(entry, t)
            values['traced_retained'], values['traced_peak'] = tracemalloc.get_traced_memory()
            tracemalloc.stop()
        result.append(values)
    return result


def validate(found, steps, values, expected, mode):
    want_found, want_steps, want_values = expected
    assert found == want_found, (found, expected)
    if found or not mode:
        assert steps == want_steps, (steps, expected)
    if not mode:
        assert tuple(values) == tuple(want_values)


def native_run(executable, items):
    result = []
    for j, item in enumerate(items):
        rows, initial, cases = queries(item)
        width = len(initial)
        rows_text = ' '.join(str(v) for row in rows for role in row for v in (len(role), *role))
        header = f'{width} {len(rows)} 65536 {8<<20}\n{rows_text}'
        tokens = [' '.join(map(str, (t, stop, mode, *entry))) for t, stop, mode, entry in cases]
        commands = [header, 'K 256', 'B 1 1025 -1 0 '+' '.join(map(str, initial))]
        commands += ['R '+line for line in tokens]+['S']
        commands += ['B 64 '+line for line in tokens]+['S', 'Q']
        data = subprocess.check_output([str(executable), '--session-profile'],
                    input='\n'.join(commands)+'\n', text=True, timeout=60).splitlines()
        cook, first = map(json.loads, data[:2])
        for line, expected, case in zip(data[2:], item['expected'], cases):
            status, steps, *v = map(int, line.split())
            validate(status == 0, steps, v, expected, case[2])
        at = 2+len(cases)
        before = json.loads(data[at])
        hot = list(map(json.loads, data[at+1:at+1+len(cases)]))
        after = json.loads(data[-1])
        times = [x['ns']/x['repeats'] for x in hot]
        k = len(times)//3
        values = dict(cook=cook['ns']/cook['repeats'], cold=first['ns'],
                      hot_short=statistics.mean(times[:k]), hot_full=statistics.mean(times[k:2*k]),
                      hot_date=statistics.mean(times[2*k:]), ledger_bytes=after['ledger_bytes'],
                      hot_growth=after['ledger_bytes']-before['ledger_bytes'],
                      gmp_retained=after['gmp_live_bytes'],
                      gmp_query_peak=max(x['gmp_peak_delta'] for x in hot))
        if j < 24:
            cmd = f'{width} {len(rows)} 0 0\n{rows_text}\nC\nQ\n'
            gate = json.loads(subprocess.check_output([str(executable), '--session-profile'],
                                  input=cmd, text=True, timeout=60))
            assert not gate['flat']
            values['empty_flat_cook'] = gate['ns']
        result.append(values)
    return result


def main():
    if len(sys.argv) > 1 and sys.argv[1] == '--python-worker':
        print(json.dumps(python_run(sys.argv[2], json.load(sys.stdin))))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('before', 'after', 'old_exe', 'new_exe', 'output'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--limit', type=int, default=0)
    parser.add_argument('--cohort', type=Path, default=STUDY/'stratified_persistent_inputs.json')
    args = parser.parse_args()
    args.output.resolve().relative_to(HERE)
    from test_l0_total_regression import literal
    items = json.loads(args.cohort.read_text(encoding='utf-8'))['records']
    random.Random(921641).shuffle(items)
    if args.limit:
        items = items[:args.limit]
    for item in items:
        rows, entry, cases = queries(item)
        item['initial_result'] = literal(rows, entry, 1025).values
        item['expected'] = []
        for t, stop, mode, values in cases:
            want = literal(rows, values, t, None if stop < 0 else stop)
            item['expected'].append((want.first_zero is not None, want.steps, () if mode else want.values))
    encoded = json.dumps(items)
    raw = {lang: {'before': [], 'after': []} for lang in ('python', 'native')}
    for i in range(args.rounds):
        for arm in (('before', 'after') if i % 2 == 0 else ('after', 'before')):
            source = getattr(args, arm).resolve()
            proc = subprocess.check_output([sys.executable, '-B', __file__, '--python-worker', str(source)],
                                          input=encoded, text=True, timeout=600)
            raw['python'][arm].append(json.loads(proc))
            exe = args.old_exe if arm == 'before' else args.new_exe
            raw['native'][arm].append(native_run(exe.resolve(), items))
            print(json.dumps(dict(round=i+1, arm=arm, words=len(items))), flush=True)
    summary = {}
    for lang, arms in raw.items():
        summary[lang] = {}
        for field in arms['before'][0][0]:
            measures = {}
            for arm, runs in arms.items():
                med = [statistics.median(run[j][field] for run in runs)
                       for j, item in enumerate(runs[0]) if field in item]
                measures[arm] = dict(sum=sum(med), median=statistics.median(med), max=max(med))
            prior = measures['before']['sum']
            measures['ratio_of_sums'] = measures['after']['sum']/prior if prior else None
            summary[lang][field] = measures
    report = dict(status='PASS', words=len(items), rounds=args.rounds, query_count_per_word=len(items[0]['expected']),
                  cohort_sha256=hashlib.sha256(args.cohort.read_bytes()).hexdigest(),
                  binaries={str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in (args.old_exe,args.new_exe)},
                  scope='isolated stratified components, not census-weighted; Ledger normalized, GMP limb allocations, Python tracemalloc',
                  keys=[item['key'] for item in items], summary=summary, records=raw)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(summary), flush=True)


if __name__ == '__main__':
    main()
