"""Compare fresh MSVC plain and PGO engines on inputs held out from training."""

import argparse
from collections import defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from sqlite3 import connect
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from d0 import Pool
from pgo_workload import _cases
from test_hierarchy import fixture, literal_hierarchy
from test_hierarchy_stop_dag import finite_cases, growth, move
from pid import Call, decode


ALTERNATING = 3444076349770118074715967255015836845401740578851


def batch(executable, lines):
    process = run((str(executable), '--batch'), input='\n'.join(lines)+'\n',
                  capture_output=True, text=True, encoding='utf-8', check=True, timeout=180)
    replies = [json.loads(line) for line in process.stdout.splitlines()]
    if process.stderr or len(replies) != len(lines) or any('error' in row for row in replies):
        raise RuntimeError((process.stderr, [row for row in replies if 'error' in row][:4]))
    return replies


def cohorts():
    train = {pid for _, pid, *_ in _cases(82415304)}
    groups = defaultdict(list)
    for label, pid, tree, horizon, stop, entries in _cases(277761945):
        if pid in train:
            continue
        cases = [(x, *literal_hierarchy(tree, x, horizon, stop)[1:]) for x in entries]
        groups[label].append((pid, horizon, stop, cases,
                              [literal_hierarchy(tree, x, horizon)[0] for x in entries]))

    for raw, original, observed, _ in finite_cases():
        pid, tree, x, names = fixture(raw, original)
        assert pid not in train
        stop = names.index(observed)
        groups['hierarchy-96'].append((pid, 1 << 96, stop, [(x, *literal_hierarchy(tree, x, 8, stop)[1:])],
                                       [literal_hierarchy(tree, x, 8)[0]]))
    raw = (Call(move(0, 1), growth(2, 3, 4)), Call(move(2, 5), growth(6, 7, 8)), move(5, 9))
    pid, _, x, names = fixture(raw, (64, 0, 1, 0, 0, 0, 1, 0, 0, 0))
    assert pid not in train
    groups['hierarchy-96'].append((pid, (1 << 96)+1, names.index(2), [(x, 1, 1, True)], None))
    pid = ALTERNATING
    assert pid not in train
    entries = [(0, 3, 0, 2, 0, (1 << 96)+i) for i in range(2)]
    states = [(0, 3, 0, 2, 3*(entries[0][-1]//2), 0),
              (0, 2, 0, 3, 3*(entries[1][-1]//2)+2, 0)]
    groups['hierarchy-96'].append((pid, 1, 5, [(x, 1, 1, True) for x in entries], states))
    return groups


def suite(engine, cases, repeats, path=None, load=False):
    roots = [f'analyze {pid}' for pid, *_ in cases]
    preamble = []
    if load:
        requests = ' '.join(f'{pid} - - - -' for pid, *_ in cases)
        preamble.append(f'loadselectedlearned {len(cases)} {requests} "{path.as_posix()}"')
    start = perf_counter_ns()
    prepared = batch(engine, [*preamble, *roots])
    cook = perf_counter_ns()-start
    if load:
        assert prepared.pop(0) == {'loaded': len(cases)}
    requests, hot, expected = [], [], []
    for meta, (pid, horizon, stop, entries, states) in zip(prepared, cases, strict=True):
        identifier = meta['id']
        for i, (x, _, date, found) in enumerate(entries):
            values = ' '.join(map(str, (len(x), *x)))
            requests.append(f'firstzerountil {identifier} {horizon} {stop} {values}')
            expected.append(('date', date, horizon))
            if states is not None:
                requests.append(f'applyl0 {identifier} {horizon} {values}')
                expected.append(('state', states[i], None))
                if not found:
                    stopped_state = states[i]
                elif pid == ALTERNATING:
                    stopped_state = states[i]
                else:
                    stopped_state = literal_hierarchy(decode(pid), x, date, stop)[0]
                requests.append(f'evaluatel0 {identifier} {horizon} {stop} {values}')
                expected.append(('stop', stopped_state, (date if found else horizon, date, found)))
                hot.append(f'benchl0 {identifier} {horizon} {repeats} {values}')
    start = perf_counter_ns()
    answers = batch(engine, [*preamble, *roots, *requests])[-len(requests):]
    first = perf_counter_ns()-start
    for answer, (mode, wanted, count) in zip(answers, expected, strict=True):
        if mode == 'date':
            assert answer['status'] in ('FOUND', 'UP_TO', 'NEVER'), answer
            assert (answer['steps'] if answer['status'] == 'FOUND' else None) == wanted, answer
            if answer['status'] == 'UP_TO':
                assert answer['steps'] == count, answer
        else:
            assert tuple(answer['values']) == wanted, answer
            if mode == 'stop':
                steps, date, stopped = count
                assert (answer['steps'], answer['terminated']) == (steps, stopped), answer
                actual = answer['first_zero']
                assert actual == date if stopped else actual is None or actual > steps, answer
    suffix = [f'save "{path.as_posix()}"'] if path is not None and not load else []
    commands = [*preamble, *roots, *requests, 'stats', *hot, *suffix]
    measured = batch(engine, commands)
    end = len(commands)-len(suffix)
    if suffix:
        assert measured[-1] == {'saved': True}
    stats = measured[end-len(hot)-1]
    timings = sorted(answer['nanoseconds']/repeats for answer in measured[end-len(hot):end])
    return dict(cook_ns=cook, first_ns=first, hot_median_ns=median(timings),
                hot_p95_ns=timings[(len(timings)-1)*95//100], stats=stats), answers


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('plain', type=Path)
    p.add_argument('pgo', type=Path)
    p.add_argument('--rounds', type=int, default=7)
    p.add_argument('--repeats', type=int, default=64)
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    engines = {name: getattr(args, name).resolve(strict=True) for name in ('plain', 'pgo')}
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    raw = {}
    groups = cohorts()
    rng = Random(94771201)
    stored = [case for label in ('D0', 'L0', 'L1') for case in groups[label][::5]]
    with TemporaryDirectory(dir=output.parent, prefix='pgo-heldout-') as directory:
        paths = {name: Path(directory)/(name+'.db') for name in engines}
        reference = suite(engines['plain'], stored, args.repeats)[1]
        for name, executable in engines.items():
            assert suite(executable, stored, args.repeats, paths[name])[1] == reference
            with closing(connect(paths[name])) as db:
                assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)
            pool = Pool().load(paths[name], programs=[case[0] for case in stored])
            for pid, horizon, _, entries, states in stored:
                assert pool.analyze(pid).apply(entries[0][0], horizon) == states[0]
        for label in (*groups, 'reopen-plain', 'reopen-pgo'):
            cases = stored if label.startswith('reopen-') else groups[label]
            path = paths[label.split('-')[1]] if label.startswith('reopen-') else None
            reference = suite(engines['plain'], cases, args.repeats, path, path is not None)[1]
            samples = raw[label] = {name: [] for name in engines}
            for _ in range(args.rounds):
                for name in rng.sample(tuple(engines), len(engines)):
                    numbers, answers = suite(engines[name], cases, args.repeats, path, path is not None)
                    assert answers == reference, (label, name)
                    samples[name].append(numbers)
    metadata = {name: dict(bytes=path.stat().st_size, sha256=sha256(path.read_bytes()).hexdigest())
                for name, path in engines.items()}
    output.write_text(json.dumps(dict(binaries=metadata, rounds=args.rounds, raw=raw), indent=2)+'\n',
                      encoding='utf8')


if __name__ == '__main__':
    main()
