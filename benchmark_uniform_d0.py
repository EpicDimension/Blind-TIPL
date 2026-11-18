"""Paired warm uniform-D0 timings against Git commit 20b3026; no Final imports.

The baseline is extracted automatically to a new temporary directory in build/.
No preexisting baseline file or native executable is required.
"""
import argparse
from datetime import datetime, timezone
import gc
import hashlib
import importlib.util
import json
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import time
import uuid

import numpy as np
from benchmark_d0 import CASES


HERE = Path(__file__).resolve().parent
BASELINE = '20b3026'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def timed(engine, inputs, loops):
    apply, cursor, answer = engine.apply, 0, None
    enabled = gc.isenabled()
    gc.disable()
    try:
        start = time.perf_counter_ns()
        for _ in range(loops):
            cursor = (cursor+1) % len(inputs)
            answer = apply(inputs[cursor], 101)
        elapsed = time.perf_counter_ns()-start
    finally:
        if enabled:
            gc.enable()
    return elapsed/loops, answer


def measure(args, output, baseline_path, commit_source):
    sources = ('d0.py', 'd0_binary.py', 'benchmark_d0.py', 'benchmark_uniform_d0.py')
    hashes = {name: digest(HERE/name) for name in sources}
    baseline_hash = hashlib.sha256(commit_source).hexdigest()
    hashes['git:'+BASELINE+':d0.py'] = baseline_hash
    token = uuid.uuid4().hex
    names = '_uniform_baseline_'+token, '_uniform_current_'+token
    baseline = load(names[0], baseline_path)
    current = load(names[1], HERE/'d0.py')
    report = dict(date_utc=datetime.now(timezone.utc).isoformat(),
                  baseline_commit=BASELINE, baseline_exact_git_blob_match=True,
                  baseline_git_blob_sha256=baseline_hash,
                  baseline_storage='new temporary directory under build/, automatically removed',
                  python=sys.version, numpy=np.__version__, platform=platform.platform(),
                  rounds=args.rounds, loops=args.loops, warmup_rounds=3,
                  horizon=101, varied_inputs=17, source_sha256=hashes,
                  command=[sys.executable, 'benchmark_uniform_d0.py', '--rounds', str(args.rounds),
                           '--loops', str(args.loops), '--output', str(output.relative_to(HERE))],
                  seed=None, input_generation='deterministic: input[j][i]=(j+1)*(i+1), j=0..16',
                  scope='uniform from_matrix apply; construction and PID decoding excluded',
                  method='same process, warmed engines, alternating old/current order in each pair',
                  timed_work='bound apply call, next input cursor and modulo; no input/result memoization',
                  gc_disabled_during_timing=True,
                  ratio_definition='current median / baseline median; >1 means slower current', cases={})
    try:
        for name, matrix in CASES.items():
            inputs = tuple(tuple((j+1)*(i+1) for i in range(len(matrix))) for j in range(17))
            engines = dict(baseline=baseline.Pool().from_matrix(matrix),
                           current=current.Pool().from_matrix(matrix))
            expected = []
            for values in inputs:
                left, right = engines['baseline'].apply(values, 101), engines['current'].apply(values, 101)
                if left != right:
                    raise AssertionError((name, values, left, right))
                expected.append(right)
            last = expected[args.loops % len(inputs)]
            samples = dict(baseline=[], current=[])
            for round_id in range(args.rounds+3):
                order = ('baseline', 'current') if round_id % 2 == 0 else ('current', 'baseline')
                gc.collect()
                for label in order:
                    ns, answer = timed(engines[label], inputs, args.loops)
                    if answer != last:
                        raise AssertionError((name, label, 'unstable result'))
                    if round_id >= 3:
                        samples[label].append(ns)
            old, new = statistics.median(samples['baseline']), statistics.median(samples['current'])
            report['cases'][name] = dict(matrix=matrix, baseline_median_ns=old,
                                        current_median_ns=new, current_over_baseline=new/old,
                                        paired_ratios=[n/o for o, n in zip(samples['baseline'], samples['current'])],
                                        samples_ns=samples,
                                        last_answer_sha256=hashlib.sha256(repr(last).encode()).hexdigest())
            print(name, 'baseline %.1f ns current %.1f ns ratio %.5f' % (old, new, new/old), flush=True)
        if (any(hashes[name] != digest(HERE/name) for name in sources) or
                digest(baseline_path) != baseline_hash):
            raise RuntimeError('benchmark sources changed during measurement')
        report['geometric_mean_ratio'] = statistics.geometric_mean(
            row['current_over_baseline'] for row in report['cases'].values())
        report['correctness'] = 'PASS'
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
        print('geometric_mean_ratio', report['geometric_mean_ratio'], flush=True)
    finally:
        for name in names:
            sys.modules.pop(name, None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rounds', type=int, default=21)
    parser.add_argument('--loops', type=int, default=3000)
    parser.add_argument('--output', default='Information/uniform_d0_regression.json')
    args = parser.parse_args()
    if args.rounds < 1 or args.loops < 1:
        parser.error('positive --rounds and --loops required')
    output = (HERE/args.output).resolve()
    if not output.is_relative_to(HERE):
        parser.error('--output must stay inside the repository')
    commit_source = subprocess.run(['git', 'show', BASELINE+':d0.py'], cwd=HERE,
                                   capture_output=True, check=True).stdout
    build = HERE/'build'
    build.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='uniform-baseline-', dir=build) as folder:
        baseline_path = Path(folder)/'d0_baseline.py'
        baseline_path.write_bytes(commit_source)
        measure(args, output, baseline_path, commit_source)


if __name__ == '__main__':
    main()
