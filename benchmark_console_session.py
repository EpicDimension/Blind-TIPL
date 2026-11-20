"""Measure console work while holding a newly learned D0 fact fixed.

Use --python-source or --native to select a frozen baseline. Output is JSON
lines; database and input files are temporary children of build/.
"""

import argparse
from itertools import islice, product
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Timer
from time import perf_counter_ns

from pid import encode


HERE = Path(__file__).resolve().parent
METRIC = re.compile(r'([0-9.]+) KB, ([0-9.]+) ms')
WIDTH = 12
ROWS = tuple(((i,), (), tuple(sorted(((i+1) % WIDTH, (i+2) % WIDTH))))
             for i in range(WIDTH))
TARGET = encode(ROWS)[0]
FULL = ' '.join('1' for _ in range(WIDTH))


def cohort(name, size):
    if name == 'mixed':
        return range(1, size+1)
    moves = tuple(((i,), (), (j,)) for i in range(3) for j in range(3) if i != j)
    prefix = (moves[0], moves[3])  # First-use order is fixed for all three names.
    return tuple(encode(prefix+rows)[0] for rows in islice(product(moves, repeat=5), size))


def collect(command, batch, source, db, timeout):
    batch.write_text(source, encoding='utf-8')
    args = [*command, '--batch', str(batch)]
    if db is not None:
        args += ['--db', str(db)]
    metrics = []
    with TemporaryFile(mode='w+t', encoding='utf-8', dir=batch.parent) as stderr:
        start = perf_counter_ns()
        with subprocess.Popen(args, cwd=HERE, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=stderr, text=True, encoding='utf-8') as console:
            timer = Timer(timeout, lambda: console.kill() if console.poll() is None else None)
            timer.start()
            try:
                for line in console.stdout:
                    match = METRIC.fullmatch(line.rstrip('\r\n'))
                    if match:
                        kb, ms = map(float, match.groups())
                        metrics.append((kb, ms, perf_counter_ns()-start))
                status = console.wait()
            finally:
                timer.cancel()
                if console.poll() is None:
                    console.kill()
        wall_ms = (perf_counter_ns()-start)/1e6
        stderr.seek(0)
        error = stderr.read()
    if status or error:
        raise RuntimeError(f'console exited with {status}: {error.strip()}')
    return metrics, wall_ms


def measure(command, folder, pids, warm, use_sqlite, timeout, *, preload_first=False):
    db = folder/'session.sqlite' if use_sqlite else None
    batch = folder/'session.txt'
    initial = f'{TARGET}\n{FULL}\n\n'
    preload = ''.join(f'{pid}\n1\n\n' for pid in pids)
    repeated = f'{TARGET}\n'+(FULL+'\n')*warm+'\n'
    new_fact = f'{TARGET}\n1\n\n'
    setup = preload+initial if preload_first else initial+preload
    metrics, wall_ms = collect(command, batch, setup+repeated+new_fact, db, timeout)
    offset = 3+3*len(pids)
    if len(metrics) != offset+warm+5:
        raise RuntimeError(f'expected {offset+warm+5} metrics, got {len(metrics)}')
    if preload_first:
        preloads, cold = metrics[:offset-3], metrics[offset-3:offset]
        preload_start_ns = 0  # Includes launching the console when this is its first phase.
    else:
        cold, preloads = metrics[:3], metrics[3:offset]
        preload_start_ns = cold[-1][2]
    warm_samples = metrics[offset+1:offset+warm+1]
    warm_close, _, novel_eval, novel_close = metrics[-4:]
    result = {
        'wall_ms': wall_ms,
        'preload_ms': (preloads[-1][2]-preload_start_ns)/1e6 if preloads else 0,
        'initial_select_ms': cold[0][1],
        'first_evaluate_ms': cold[1][1],
        'initial_checkpoint_ms': cold[2][1],
        'preload_cook_ms': sum(ms for _, ms, _ in preloads[::3]),
        'preload_evaluate_ms': sum(ms for _, ms, _ in preloads[1::3]),
        'preload_checkpoint_ms': sum(ms for _, ms, _ in preloads[2::3]),
        'preload_reported_retained_kb': sum(kb for i, (kb, _, _) in enumerate(preloads) if i % 3 != 2),
        'hot_p50_ms': median(ms for _, ms, _ in warm_samples),
        'hot_wall_us_per_input': (warm_samples[-1][2]-metrics[offset][2])/(1000*warm),
        'hot_max_reported_growth_kb': max(kb for kb, _, _ in warm_samples),
        'no_change_checkpoint_ms': warm_close[1],
        'no_change_written_bytes': round(warm_close[0]*1000),
        'new_fact_evaluate_ms': novel_eval[1],
        'new_fact_reported_growth_kb': novel_eval[0],
        'new_fact_checkpoint_ms': novel_close[1],
        'new_fact_written_bytes': round(novel_close[0]*1000),
    }
    if use_sqlite:
        if result['no_change_written_bytes'] or not result['new_fact_written_bytes']:
            raise RuntimeError('expected zero bytes for the repeated input and new bytes for the new mask')
        restore, _ = collect(command, batch, new_fact, db, timeout)
        if len(restore) != 3 or restore[2][0]:
            raise RuntimeError('the restored mask unexpectedly learned new data')
        result['restore_ms'] = restore[0][1]
        result['restore_reported_retained_kb'] = restore[0][0]
        result['restore_first_evaluation_ms'] = restore[1][1]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine', choices=('python', 'gmp'), required=True)
    parser.add_argument('--native', type=Path, default=HERE/'build'/('console.exe' if os.name == 'nt' else 'console'))
    parser.add_argument('--python-source', type=Path, default=HERE)
    parser.add_argument('--cohort', choices=('mixed', 'uniform'), default='mixed')
    parser.add_argument('--sizes', type=int, nargs='+', default=(250, 2000))
    parser.add_argument('--warm', type=int, default=120)
    parser.add_argument('--preload-first', action='store_true',
                        help='also measure the first selection and evaluation of the target after loading the cohort')
    parser.add_argument('--without-sqlite', action='store_true')
    parser.add_argument('--timeout', type=float, default=1800)
    args = parser.parse_args()
    if args.warm < 1 or args.timeout <= 0 or any(size < 0 for size in args.sizes):
        parser.error('positive warm count and timeout and nonnegative cohort sizes required')
    if args.cohort == 'uniform' and max(args.sizes) > 6**5:
        parser.error('the uniform cohort contains at most 7776 PID')
    command = ([sys.executable, '-B', str((args.python_source/'console.py').resolve())]
               if args.engine == 'python' else [str(args.native.resolve())])
    build = (HERE/'build').resolve()
    build.mkdir(exist_ok=True)
    for size in args.sizes:
        with TemporaryDirectory(dir=build, prefix='console-session-') as name:
            folder = Path(name).resolve()
            if folder.parent != build:
                raise RuntimeError('unexpected benchmark directory')
            result = measure(command, folder, cohort(args.cohort, size), args.warm,
                             not args.without_sqlite, args.timeout, preload_first=args.preload_first)
            print(json.dumps(dict(engine=args.engine, cohort=args.cohort, pids=size,
                                  sqlite=not args.without_sqlite, warm=args.warm,
                                  preload_first=args.preload_first, **result)), flush=True)


if __name__ == '__main__':
    main()
