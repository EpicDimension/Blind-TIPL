"""Measure mixed Python/GMP console batches on the same WAL/FULL file."""
from native_test_paths import ensure_test_paths
ensure_test_paths()
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from itertools import chain
from math import ceil
import hashlib
import json
import os
from pathlib import Path
import platform
import re
from random import Random
from statistics import median
from subprocess import PIPE, Popen, TimeoutExpired
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter_ns, sleep

import sqlite3

from d0 import Pool
from d0_sqlite import SqliteWindow
from pid import Call, decode, encode
from test_d0_sqlite import Native
from test_hierarchy import literal_hierarchy, native_query


METRIC = re.compile(r'^(\d+\.\d{4}) KB, (\d+\.\d{4}) ms$')
ROOT = Path(__file__).resolve().parent
BUILD = ROOT/'build'
MODES = ('parallel', 'parallel-pinned', 'serial', 'serial-pinned')


class WriterFailure(RuntimeError):
    def __init__(self, worker, status, transcript, stderr):
        super().__init__(f'{worker} writer failed with exit status {status}: {stderr.strip()}')
        self.worker, self.status = worker, status
        self.transcript, self.stderr = transcript, stderr


def input_row(rng, width):
    n = rng.randrange(1, 3)
    g = rng.randrange(3)
    t = rng.randrange(3)
    variables = rng.sample(range(width), min(width, n+g+t))
    return tuple(variables[:n]), tuple(variables[n:n+g]), tuple(variables[n+g:])


def generated_programs():
    rng = Random(265018)
    width = 7
    outer, inner = 5, 6
    shared = (((0,), (1,), (2,)), ((2,), (), (0,)))
    for i in range(256):
        if i < 96:
            child = Call(((inner,), (), ()), tuple(input_row(rng, 5) for _ in range(4)))
            nested = (child, *(input_row(rng, 5) for _ in range(2)))
            body = (Call(((outer,), (), ()), nested), *(input_row(rng, 5) for _ in range(4)))
        elif i < 160:
            body = (Call(((outer,), (), ()), shared), *(input_row(rng, 5) for _ in range(3)))
        else:
            body = tuple(input_row(rng, width) for _ in range(4))
        values = tuple(rng.randrange(1, 5) for _ in range(width))
        pid, names = encode(body, index_to_name=True)
        yield pid, tuple(values[v] for v in names), None
    for pid in range(1, 257):
        body = decode(pid)
        _, names = encode(body, index_to_name=True)
        yield pid, tuple(rng.randrange(1, 5) for _ in names), None


def file_programs(paths):
    for path in paths:
        for line in path.read_text(encoding='ascii').splitlines():
            if not line.strip():
                continue
            pid, width, *data = map(int, line.split())
            if len(data) != width*2:
                raise ValueError(f'{path}: invalid input/expected width for PID {pid}')
            yield pid, tuple(data[:width]), tuple(data[width:])


def read_bank(paths):
    bank = []
    pids = set()
    programs = file_programs(paths) if paths else generated_programs()
    for pid, values, expected in programs:
        if pid in pids:
            continue
        pids.add(pid)
        body = decode(pid)
        output = literal_hierarchy(body, values, 1)[0]
        assert any(values) and (expected is None or output == expected)
        bank.append((pid, values, output, literal_hierarchy(body, values, 5, 0)))
    return bank


def write_batch(path, bank):
    inputs, expected = [], []
    for pid, values, output, _ in bank:
        line = ' '.join(map(str, values))
        inputs.extend((str(pid), line, '0'))
        expected.extend((f'0> {pid}', '<metric>', f'{len(values)}> {line}',
                         ' '.join(map(str, output)), '<metric>', f'{len(values)}> 0', '<metric>'))
    inputs.pop()  # Report the final checkpoint including EOF close.
    expected[-2] = f'{len(bank[-1][1])}> '
    expected.append('0> ')
    path.write_text('\n'.join(inputs), encoding='ascii')
    return expected


def wal_size(path):
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def quantile(samples, q):
    return sorted(samples)[ceil(q*len(samples))-1]


def run_writer(worker, command, env, path, batch, expected, gate, started):
    gate.wait(timeout=30)
    began = perf_counter_ns()
    with Popen([*command, '--db', path.name, '--batch', batch.name], cwd=path.parent,
               env=env, stdout=PIPE, stderr=PIPE, text=True, encoding='utf8') as proc:
        try:
            completed, error = proc.communicate(timeout=100)
        except TimeoutExpired:
            proc.kill()
            completed, error = proc.communicate()
            raise WriterFailure(worker, proc.returncode, completed, error+'\nwriter timed out') from None
        except BaseException:
            proc.kill()
            proc.communicate()
            raise
        ended = perf_counter_ns()
    if error or proc.returncode:
        raise WriterFailure(worker, proc.returncode, completed, error)
    output, metrics, traces = [], [], []
    for line in completed.splitlines():
        if line.startswith('WAL_SNAPSHOT '):
            traces.append(tuple(map(int, line.removeprefix('WAL_SNAPSHOT ').split())))
            continue
        match = METRIC.fullmatch(line)
        if match:
            output.append('<metric>')
            metrics.append(tuple(map(float, match.groups())))
        else:
            output.append(line)
    if output != expected:
        first = next(((i, a, b) for i, (a,b) in enumerate(zip(output, expected)) if a!=b), None)
        mismatch = f'transcript mismatch, observed {len(output)} lines, expected {len(expected)}, first {first}'
        raise WriterFailure(worker, proc.returncode, completed, mismatch)
    assert len(metrics) == 3*((len(expected)-1)//7) and len(metrics) >= 3
    if traces:
        assert len(traces) == len(metrics)//3, (worker, len(traces), len(metrics))
    return {'pid': proc.pid, 'window_ms': [(t-started)/1e6 for t in (began, ended)],
            'select_ms': [ms for _,ms in metrics[::3]], 'eval_ms': [ms for _,ms in metrics[1::3]],
            'save_ms': [ms for _,ms in metrics[2::3]], 'bytes': [kb for kb,_ in metrics[2::3]],
            'wal_commit_bytes': traces}


def verify(db_path, bank, split, native):
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute('PRAGMA quick_check').fetchone() == ('ok',)
        assert conn.execute('PRAGMA journal_mode').fetchone() == ('wal',)
        assert conn.execute('SELECT count(*) FROM l0_programs').fetchone() == (len(bank),)
    gmp_rows = split['gmp']
    pool = Pool().load(db_path, programs=[r[0] for r in gmp_rows])
    for pid, values, output, stop in gmp_rows:
        analysis = pool.analyze(pid)
        assert analysis.apply(values) == output
        got = analysis.evaluate(values, 5, stop_variable=0)
        assert (got.values, got.steps, got.first_zero, got.terminated) == stop, pid
    os.environ['D0_CPP_EXE'] = str(native)
    with Native() as client:
        client.request('load '+json.dumps(db_path.as_posix()))
        for pid, values, output, stop in split['python']:
            ident = client.request(f'analyze {pid} - - - -')['id']
            assert tuple(native_query(client, 'applyl0', ident, values, 1)['values']) == output, pid
            got = native_query(client, 'evaluatel0', ident, values, 5, 0)
            assert (tuple(got['values']), got['steps'], got['first_zero'], got['terminated']) == stop, pid


def measure(path, batches, expected, commands, env, parallel, pin, seed_count, total):
    wal = path.with_name(path.name+'-wal')
    watcher = closing(sqlite3.connect(path, isolation_level=None)) if pin else nullcontext()
    with watcher as conn:
        if pin:
            assert conn.execute('PRAGMA journal_mode').fetchone() == ('wal',)
            conn.execute('PRAGMA synchronous=FULL')
            conn.execute('BEGIN')
            assert conn.execute('SELECT count(*) FROM l0_programs').fetchone() == (seed_count,)
        started = perf_counter_ns()
        samples = []
        outputs = {}
        with ThreadPoolExecutor(max_workers=2) as workers:
            def submit(name, gate):
                return workers.submit(run_writer, name, commands[name], env, path, batches[name],
                                      expected[name], gate, started)

            def observe(tasks):
                while not all(item.done() for item in tasks):
                    samples.append(((perf_counter_ns()-started)/1e6, wal_size(wal)))
                    sleep(.001)

            if parallel:
                gate = Barrier(2)
                waiting = {name: submit(name, gate) for name in commands}
                observe(waiting.values())
                for name, item in waiting.items():
                    outputs[name] = item.result()
                windows = [output['window_ms'] for output in outputs.values()]
                assert max(begin for begin, _ in windows) < min(end for _, end in windows)
            else:
                for name in commands:
                    item = submit(name, Barrier(1))
                    observe((item,))
                    outputs[name] = item.result()
        wall = (perf_counter_ns()-started)/1e6
        pre = wal_size(wal)
        drain_ms = 0
        if pin:
            assert conn.execute('SELECT count(*) FROM l0_programs').fetchone() == (seed_count,)
            t = perf_counter_ns()
            conn.rollback()
            assert conn.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone() == (0,0,0)
            drain_ms = (perf_counter_ns()-t)/1e6
            assert conn.execute('SELECT count(*) FROM l0_programs').fetchone() == (total,)
        post = wal_size(wal)
    if pin:
        assert post == 0 and wal_size(wal) == 0
    return {'wall_ms': wall, 'wal_samples': samples,
            'wal_peak_poll': max((b for _,b in samples), default=pre),
            'wal_before_drain': pre, 'wal_after_drain': post, 'drain_ms': drain_ms, 'writers': outputs}


def summary(report):
    for arm, runs in report.items():
        for engine in ('python', 'gmp'):
            vals = [r['writers'][engine]['save_ms'] for r in runs]
            print(arm, engine, len(vals)*len(vals[0]),
                  'med/p95/p99/max ms', *[round(median(quantile(v,q) for v in vals),4)
                                         for q in (.5,.95,.99,1)],
                  'pooled p99', round(quantile(list(chain.from_iterable(vals)), .99),4), flush=True)
        print(arm, 'wall ms', round(median(r['wall_ms'] for r in runs),3),
              'WAL peak', int(max(r['wal_peak_poll'] for r in runs)),
              'post writers', int(max(r['wal_before_drain'] for r in runs)),
              'pinned drain median/max ms', round(median(r['drain_ms'] for r in runs),3),
              round(max(r['drain_ms'] for r in runs),3), flush=True)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--rounds', type=int, default=5)
    parser.add_argument('--modes', nargs='+', choices=MODES, default=MODES)
    parser.add_argument('--report', type=Path, default=BUILD/'benchmark-wal.json')
    parser.add_argument('--native', type=Path, required=True, help='console with corrected SQLite')
    parser.add_argument('--native-reader', type=Path, required=True, help='batch engine with corrected SQLite')
    parser.add_argument('--python-console', type=Path, default=ROOT/'console.py')
    parser.add_argument('--fixture', action='append', type=Path, help='PID width values expected_state text file')
    parser.add_argument('--limit', type=int)
    args = parser.parse_args()
    if not SqliteWindow.wal_full_available():
        parser.error(f'Python needs SQLite with the WAL reset fix (loaded {sqlite3.sqlite_version})')
    if args.rounds < 1 or args.limit is not None and args.limit < 2:
        parser.error('rounds must be positive and limit must be at least two')
    bank = read_bank(args.fixture)[:args.limit]
    if len(bank) < 2:
        parser.error('at least two unique PID are required')
    rng = Random(783904)
    rng.shuffle(bank)
    split = {'python': bank[::2], 'gmp': bank[1::2]}
    seed = bank[::3]
    report = {arm: [] for arm in args.modes}
    commands = {'python': [sys.executable, '-B', args.python_console.resolve(strict=True)],
                'gmp': [args.native.resolve(strict=True)]}
    reader = args.native_reader.resolve(strict=True)
    env = os.environ.copy()
    # The same PYTHONPATH selects a fixed SQLite module in this process and
    # in the Python writer. Append the project for optional tracing wrappers.
    env['PYTHONPATH'] = os.pathsep.join(filter(None, (env.get('PYTHONPATH'), str(ROOT))))
    metadata = {
        'platform': platform.platform(), 'python': platform.python_version(),
        'python_sqlite': sqlite3.sqlite_version, 'commands': commands,
        'native_sha256': hashlib.sha256(commands['gmp'][0].read_bytes()).hexdigest(),
        'reader_sha256': hashlib.sha256(reader.read_bytes()).hexdigest(),
        'commits_per_engine_round': {name: len(rows) for name,rows in split.items()},
        'seeded_roots': len(seed), 'fixtures': list(map(str, args.fixture or ())),
    }
    BUILD.mkdir(exist_ok=True)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=BUILD, prefix='mixed-wal-') as scratch:
        scratch = Path(scratch)
        source = scratch/'seed.sqlite'
        pool = Pool()
        for pid, values, *_ in seed:
            pool.analyze(pid).apply(values)
        pool.save(source)
        frozen = source.read_bytes()
        batches = {name: scratch/f'{name}.txt' for name in split}
        expected = {name: write_batch(batches[name], rows) for name,rows in split.items()}
        for round_ in range(args.rounds):
            for arm in rng.sample(args.modes, len(args.modes)):
                path = scratch/f'{arm}-{round_}.sqlite'
                path.write_bytes(frozen)
                with closing(sqlite3.connect(path, isolation_level=None)) as db:
                    assert db.execute('PRAGMA journal_mode=WAL').fetchone() == ('wal',)
                writer_order = dict(rng.sample(list(commands.items()), len(commands)))
                try:
                    outcome = measure(path, batches, expected, writer_order, env, arm.startswith('parallel'),
                                      arm.endswith('pinned'), len(seed), len(bank))
                    verify(path, bank, split, reader)
                except WriterFailure as exc:
                    failure = {
                        'round': round_, 'arm': arm, 'writer': exc.worker, 'exit': exc.status,
                        'stderr': exc.stderr, 'transcript': exc.transcript,
                    }
                    with TemporaryDirectory(dir=args.report.parent, prefix='wal-failure-') as staging:
                        copy = Path(staging)/'cache.sqlite'
                        try:
                            with closing(sqlite3.connect(path)) as live, closing(sqlite3.connect(copy)) as saved:
                                live.backup(saved)
                            failed_db = args.report.with_name(f'{args.report.stem}-failed-{round_}-{arm}.sqlite')
                            copy.replace(failed_db)
                            failure['database'] = str(failed_db)
                        except (OSError, sqlite3.Error) as backup_error:
                            failure['backup_error'] = str(backup_error)
                    args.report.write_text(json.dumps({'metadata': metadata, 'runs': report,
                                                      'failure': failure}, default=str, indent=2)+'\n',
                                           encoding='utf8')
                    raise
                report[arm].append(outcome)
                print(round_,arm,round(outcome['wall_ms'],3),outcome['wal_peak_poll'], flush=True)
                args.report.write_text(json.dumps({'metadata': metadata, 'runs': report},
                                                  default=str, indent=2)+'\n', encoding='utf8')
    summary(report)


if __name__ == '__main__':
    main()
