"""Exact A/B for the seed-envelope merge and positive-flow NEVER proof.

Both executables use their own in-process clocks. Python supplies literal
original-pass state checks and exact all-path first-zero expectations.
"""
from native_test_paths import ensure_test_paths, project_file
ensure_test_paths()
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import statistics
from unittest.mock import patch

from benchmark_feedback_plan import fixtures, long_delay_fixtures, prepare
from d0 import Pool
from pid import Limits
from test_d0_sqlite import Native
from test_finite_returns import literal, monomial_word

HERE = Path(__file__).resolve().parent


def measure(binary, cases, samples, maximum_repetitions):
    binary = binary.resolve()
    before = hashlib.sha256(binary.read_bytes()).hexdigest()
    records = []
    with patch.dict(os.environ, {'D0_CPP_EXE': str(binary)}), Native() as native:
        for case in cases:
            meta = native.request(f'analyze {case["pid"]} 0 - - -')
            assert meta['complete'], case['name']
            identifier = meta['id']
            text = str(len(case['values']))+' '+' '.join(map(str, case['values']))
            probe = native.request(f'benchl0 {identifier} {case["T"]} 1 {text}')['ns_per_apply']
            apply_repetitions = min(maximum_repetitions, max(1, int(5_000_000/max(probe, 1))))
            applied = [native.request(f'benchl0 {identifier} {case["T"]} {apply_repetitions} {text}')
                       for _ in range(samples)]
            assert all(tuple(x['values']) == case['expected'] for x in applied), case['name']
            probe = native.request(f'benchfirstzeroknown {identifier} {case["stop"]} 1 {text}')['ns_per_query']
            zero_repetitions = min(maximum_repetitions, max(1, int(5_000_000/max(probe, 1))))
            zeros = [native.request(f'benchfirstzeroknown {identifier} {case["stop"]} {zero_repetitions} {text}')
                     for _ in range(samples)]
            assert all(x['step'] == case['zero'] for x in zeros), case['name']
            records.append(dict(name=case['name'],
                apply_median_ns=statistics.median(x['ns_per_apply'] for x in applied),
                first_zero_median_ns=statistics.median(x['ns_per_query'] for x in zeros),
                apply_samples_ns=[x['ns_per_apply'] for x in applied],
                first_zero_samples_ns=[x['ns_per_query'] for x in zeros],
                apply_repetitions=apply_repetitions, first_zero_repetitions=zero_repetitions))
            print(binary.name, case['name'], round(records[-1]['first_zero_median_ns']), 'ns', flush=True)
    after = hashlib.sha256(binary.read_bytes()).hexdigest()
    assert before == after
    return dict(path=str(binary), sha256=before, records=records)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--baseline', default='build/d0-final.exe')
    parser.add_argument('--candidate', default='build/d0.exe')
    parser.add_argument('--samples', type=int, default=5)
    parser.add_argument('--max-repetitions', type=int, default=200)
    parser.add_argument('--output', default='Information/monomial_optimization_benchmarks.json')
    args = parser.parse_args()
    raw_cases = [next(fixtures()), *long_delay_fixtures()]
    rows, n = monomial_word(17, 19, 1, 2)
    raw_cases.append(('one_age_initial_zero', 'return', rows, (0, 1)+(0,)*(n-2), 257, 0))
    cases = []
    for name, family, rows, initial, horizon, variable in raw_cases:
        number, program, values, labels = prepare(rows, initial)
        analysis = Pool().analyze(number, Limits(max_depth=0))
        assert tuple(part.word._strategy for part in analysis.parts) == (family,)
        expected = values
        for _ in range(horizon):
            expected = literal(program, expected)
        assert analysis.apply(values, horizon) == expected
        zero = analysis.first_zero(values, labels[variable])
        if zero is not None and zero <= 10000:
            state = values
            for _ in range(zero):
                assert state[labels[variable]] > 0
                state = literal(program, state)
            assert state[labels[variable]] == 0
        cases.append(dict(name=name, pid=number, T=horizon, stop=labels[variable],
                          values=values, zero=zero, expected=expected))
    baseline = measure(HERE/args.baseline, cases, args.samples, args.max_repetitions)
    candidate = measure(HERE/args.candidate, cases, args.samples, args.max_repetitions)
    gains = [dict(name=a['name'],
                  apply_speedup=a['apply_median_ns']/b['apply_median_ns'],
                  first_zero_speedup=a['first_zero_median_ns']/b['first_zero_median_ns'])
             for a, b in zip(baseline['records'], candidate['records'])]
    report = dict(status='PASS', created_utc=datetime.now(timezone.utc).isoformat(),
        baseline=baseline, candidate=candidate, ratios=gains,
        cases=[{k: v for k, v in c.items() if k != 'expected'} for c in cases],
        source_sha256={name: hashlib.sha256(project_file(name).read_bytes()).hexdigest() for name in
                       ('finite_returns_monomial.py', 'finite_returns_monomial.hpp')},
        scope='Same admissions, snapshots and exact answers. Dense windows can certify NEVER; sparse/gcd/equal-growth windows retain the exact envelope fallback.',
        measurement='Worker in-process clocks only; adaptive 5 ms batches, bounded by --max-repetitions; no IPC averages.',
        limitation='These deterministic cases establish measured changes, not universal optimality.')
    (HERE/args.output).write_text(json.dumps(report, indent=2)+'\n')


if __name__ == '__main__':
    main()
