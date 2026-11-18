"""Compare fresh MSVC plain and PGO engines on inputs held out from training."""
from native_test_paths import ensure_test_paths
ensure_test_paths()

import argparse
from collections import defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from sqlite3 import connect
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from compiler.backends import GmpEvaluator
from d0 import Pool
from pgo_workload import _cases, training_cases
from test_d0_protocol import running
from test_hierarchy import fixture, literal_hierarchy
from test_hierarchy_stop_dag import finite_cases, growth, move
from pid import Call, decode


ALTERNATING = 3444076349770118074715967255015836845401740578851
HOLDOUT_SEED = 277761945


def literal_case(tree, values, horizon, stop):
    stopped = literal_hierarchy(tree, values, horizon, stop)
    return (values, *stopped[1:], stopped[0])


def wide_flat():
    horizon = (1 << 96) + 27
    wide = (1 << 383) + 19
    double = (((0,), (), (1, 2)), move(1, 0), move(2, 3), move(3, 0))
    pid, tree, x, names = fixture(double, (wide, 4, 1, 0))
    stop = names.index(1)
    yield 'D0-wide', (pid, 256, stop, [literal_case(tree, x, 256, stop)],
                      [literal_hierarchy(tree, x, 256)[0]])

    delta = (((0, 1), (), (2,)), move(2, 1), move(3, 4),
             ((4,), (), (3, 5)), move(6, 5))
    fuel = horizon-1
    pid, tree, x, names = fixture(delta, (fuel, 1, 0, 7, 0, wide, 4))

    def state(steps):
        values = (max(fuel-steps, 0), 1, 0, 7, 0, wide+7*steps+4, 0)
        return tuple(values[v] for v in names)

    assert literal_hierarchy(tree, x, 4)[0] == state(4)
    stop = names.index(0)
    yield 'L0-wide', (pid, horizon, stop, [(x, fuel, fuel, True, state(fuel))], [state(horizon)])


def cohorts():
    train = {pid for _, pid, *_ in training_cases('representative')}
    groups = defaultdict(list)
    for label, pid, tree, horizon, stop, entries in _cases(HOLDOUT_SEED):
        if pid in train:
            continue
        cases = [literal_case(tree, x, horizon, stop) for x in entries]
        groups[label].append((pid, horizon, stop, cases,
                              [literal_hierarchy(tree, x, horizon)[0] for x in entries]))

    for label, case in wide_flat():
        groups[label].append(case)
    for raw, original, observed, _ in finite_cases():
        pid, tree, x, names = fixture(raw, original)
        stop = names.index(observed)
        values, elapsed, date, found, stopped = literal_case(tree, x, 8, stop)
        final = literal_hierarchy(tree, x, 8)[0]
        assert literal_hierarchy(tree, final, 1)[0] == final
        horizon = 1 << 96
        groups['hierarchy-96'].append((pid, horizon, stop,
                                       [(values, elapsed if found else horizon, date, found, stopped)],
                                       [final]))
    raw = (Call(move(0, 1), growth(2, 3, 4)), Call(move(2, 5), growth(6, 7, 8)), move(5, 9))
    pid, _, x, names = fixture(raw, (64, 0, 1, 0, 0, 0, 1, 0, 0, 0))
    groups['hierarchy-96'].append((pid, (1 << 96)+1, names.index(2), [(x, 1, 1, True, None)], None))
    pid = ALTERNATING
    entries = [(0, 3, 0, 2, 0, (1 << 96)+i) for i in range(2)]
    states = [(0, 3, 0, 2, 3*(entries[0][-1]//2), 0),
              (0, 2, 0, 3, 3*(entries[1][-1]//2)+2, 0)]
    groups['hierarchy-96'].append((pid, 1, 5, [(x, 1, 1, True, state)
                                               for x, state in zip(entries, states, strict=True)], states))
    identifiers = {case[0] for cases in groups.values() for case in cases}
    if identifiers & train:
        raise ValueError('a directed holdout PID appears in PGO training')
    return groups


def summary(samples):
    ordered = sorted(samples)
    return {'count': len(ordered), **{f'p{percentile}': ordered[
        (percentile*len(ordered)+99)//100-1] for percentile in (50, 95, 99)}}


def suite(engine, cases, repeats, path=None, load=False):
    timings = defaultdict(list)
    answers = []
    hot = []
    with running(engine, 180) as channel:
        def request(metric, command):
            start = perf_counter_ns()
            answer = channel.request(command)
            timings[metric].append(perf_counter_ns()-start)
            return answer

        # Handshake with the resident worker before timing the first operation.
        channel.request('stats')
        if load:
            requests = ' '.join(f'{pid} - - - -' for pid, *_ in cases)
            reply = request('restore_rtt_ns',
                            f'{load} {len(cases)} {requests} {json.dumps(path.as_posix())}')
            assert reply == {'loaded': len(cases)}
        for pid, horizon, stop, entries, states in cases:
            meta = request('analyze_rtt_ns', f'analyze {pid}')
            identifier = meta['id']
            for i, (x, elapsed, date, found, stopped) in enumerate(entries):
                assert meta['width'] == len(x)
                values = ' '.join(map(str, (len(x), *x)))
                answer = request('date_rtt_ns', f'firstzerountil {identifier} {horizon} {stop} {values}')
                assert answer['status'] in ('FOUND', 'UP_TO', 'NEVER'), answer
                assert (answer['steps'] if answer['status'] == 'FOUND' else None) == date, answer
                if answer['status'] == 'UP_TO':
                    assert answer['steps'] == horizon, answer
                answers.append(answer)
                if states is None:
                    continue
                answer = request('state_rtt_ns', f'applyl0 {identifier} {horizon} {values}')
                assert tuple(answer['values']) == states[i], answer
                answers.append(answer)
                answer = request('stop_after_date_rtt_ns',
                                 f'evaluatel0 {identifier} {horizon} {stop} {values}')
                assert (tuple(answer['values']), answer['steps'], answer['terminated']) == (
                    stopped, elapsed, found), answer
                actual = answer['first_zero']
                assert actual == date if found else actual is None or actual > elapsed, answer
                answers.append(answer)
                hot.append((f'benchl0 {identifier} {horizon} {repeats} {values}', states[i]))
        stats = channel.request('stats')
        for command, wanted in hot:
            answer = channel.request(command)
            assert tuple(answer['values']) == wanted, answer
            timings['hot_apply_native_ns'].append(answer['nanoseconds']/repeats)
        if path is not None and not load:
            assert request('save_rtt_ns', f'save {json.dumps(path.as_posix())}') == {'saved': True}
    return dict(timings={metric: summary(values) for metric, values in timings.items()}, stats=stats), answers


def binary_corpus(groups):
    result = []
    for label in ('D0', 'L0', 'L1', 'D0-wide', 'L0-wide'):
        for pid, _, _, entries, _ in groups[label][::5]:
            tree = decode(pid)
            request = tuple((pid, row[0]) for row in entries)*4
            expected = tuple(literal_hierarchy(tree, row[0], 1)[0] for row in entries)*4
            result.append((request, expected))
    return result


def binary_suite(engine, corpus):
    cold, hot = [], []
    with GmpEvaluator(engine).session() as evaluator:
        for requests, expected in corpus:
            for samples in (cold, hot):
                start = perf_counter_ns()
                actual = tuple(evaluator.apply_many(requests))
                samples.append((perf_counter_ns()-start)/len(requests))
                assert actual == expected, (requests, actual)
    return dict(first_binary_row_rtt_ns=summary(cold), hot_binary_row_rtt_ns=summary(hot))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('plain', type=Path)
    p.add_argument('pgo', type=Path)
    p.add_argument('--legacy-pgo', type=Path)
    p.add_argument('--rounds', type=int, default=7)
    p.add_argument('--repeats', type=int, default=64)
    p.add_argument('--limit-per-cohort', type=int, help='truncate cohorts for a smoke run')
    p.add_argument('--no-sqlite', action='store_true', help='compare binaries built without SQLite')
    p.add_argument('--build-metrics', type=Path, help='include measured compile, link and training timings as JSON')
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    if args.rounds < 1 or args.repeats < 1 or (
        args.limit_per_cohort is not None and args.limit_per_cohort < 1
    ):
        p.error('rounds, repeats and cohort limit must be positive')
    engines = {name: path.resolve(strict=True)
               for name, path in (('plain', args.plain), ('pgo', args.pgo), ('legacy-pgo', args.legacy_pgo))
               if path is not None}
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    raw = {}
    groups = cohorts()
    if args.limit_per_cohort is not None:
        groups = {label: cases[:args.limit_per_cohort] for label, cases in groups.items()}
    wire = binary_corpus(groups)
    rng = Random(94771201)
    stored = [case for label in ('D0', 'L0', 'L1', 'D0-wide', 'L0-wide') for case in groups[label][::5]]
    with TemporaryDirectory(dir=output.parent, prefix='pgo-heldout-') as directory:
        jobs = [(label, cases, None, False) for label, cases in groups.items()]
        if not args.no_sqlite:
            reference = suite(engines['plain'], stored, args.repeats)[1]
            for name, executable in engines.items():
                path = Path(directory)/(name+'.db')
                assert suite(executable, stored, args.repeats, path)[1] == reference
                with closing(connect(path)) as db:
                    assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)
                pool = Pool().load(path, programs=[case[0] for case in stored])
                for pid, horizon, _, entries, states in stored:
                    assert pool.analyze(pid).apply(entries[0][0], horizon) == states[0]
                for mode, command in (('structure', 'loadselected'), ('learned', 'loadselectedlearned')):
                    jobs.append((f'reopen-{mode}-{name}', stored, path, command))
        for label, cases, path, load in jobs:
            reference = suite(engines['plain'], cases, args.repeats, path, load)[1]
            samples = raw[label] = {name: [] for name in engines}
            for _ in range(args.rounds):
                for name in rng.sample(tuple(engines), len(engines)):
                    numbers, answers = suite(engines[name], cases, args.repeats, path, load)
                    assert answers == reference, (label, name)
                    samples[name].append(numbers)
        samples = raw['compiler-transport'] = {name: [] for name in engines}
        for _ in range(args.rounds):
            for name in rng.sample(tuple(engines), len(engines)):
                samples[name].append(binary_suite(engines[name], wire))
    metadata = {name: dict(bytes=path.stat().st_size, sha256=sha256(path.read_bytes()).hexdigest())
                for name, path in engines.items()}
    sizes = {label: dict(roots=len(cases), entries=sum(len(case[3]) for case in cases))
             for label, cases in groups.items()}
    report = dict(binaries=metadata, corpus=sizes, seed=HOLDOUT_SEED, rounds=args.rounds,
                  repeats=args.repeats, sqlite=not args.no_sqlite, raw=raw)
    if args.build_metrics is not None:
        report['build'] = json.loads(args.build_metrics.read_text(encoding='utf-8-sig'))
    output.write_text(json.dumps(report, indent=2)+'\n', encoding='utf8')


if __name__ == '__main__':
    main()
