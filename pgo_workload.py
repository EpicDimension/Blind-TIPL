"""Deterministic, small profile corpus for the native Windows build."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
from random import Random
from subprocess import DEVNULL, run
from tempfile import TemporaryDirectory
from time import perf_counter

from pid import Call, decode, encode


TRAIN_SEED = 82415304
PROFILES = ('representative', 'legacy')


def _width(program):
    highest = -1
    for instruction in program:
        row = instruction.header if isinstance(instruction, Call) else instruction
        highest = max(highest, max(v for role in row for v in role))
        if isinstance(instruction, Call):
            highest = max(highest, _width(instruction.body)-1)
    return highest+1


def _programs(seed):
    rng = Random(seed)
    seen = set()
    for group in ('D0', 'L0', 'L1'):
        programs = []
        while len(programs) < 80:
            pid = rng.getrandbits(rng.choice((18, 32, 64, 96))) or 1
            if pid in seen:
                continue
            raw = decode(pid)
            calls = any(isinstance(row, Call) for row in raw)
            if group == 'L1':
                if not calls:
                    continue
            elif calls or (group == 'D0') != all(len(row[0]) == 1 for row in raw):
                continue
            seen.add(pid)
            programs.append((pid, raw))
        yield group, programs


def _cases(seed):
    rng = Random(seed+1)
    for group, programs in _programs(seed):
        for i, (pid, raw) in enumerate(programs):
            n = _width(raw)
            horizon = (1, 1, 2, 4, 8, 32)[i%6]
            if group == 'L1':
                # Keep nested loop countdowns inexpensive even in instrumented builds.
                horizon = min(horizon, 4)
                size = 2
            else:
                size = (3, 4, 8, 64)[i%4]
            entries = tuple(tuple(rng.getrandbits(size) if rng.randrange(4) else 0
                                  for _ in range(n)) for _ in range(4))
            yield group, pid, raw, horizon, i%n, entries


def _directed_case(group, tree, horizon, stop, entries):
    identifier, names = encode(tree, index_to_name=True)
    return (group, identifier, decode(identifier), horizon, names.index(stop),
            tuple(tuple(row[v] for v in names) for row in entries))


def _directed_cases():
    large = (1 << 511) + 17
    horizon = (1 << 96) + 3
    double = (((0,), (), (1, 2)), ((1,), (), (0,)), ((2,), (), (0,)))
    guarded = (((0,), (3,), (1, 2)), ((1,), (), (0,)), ((2,), (), (0,)),
               ((3,), (4,), (5,)))
    delta = (((0, 1), (), (2,)), ((2,), (), (1,)),
             ((3,), (), (4,)), ((4,), (), (3, 5)))
    nested = (Call(((0,), (), (1,)), (
        Call(((2,), (), (3,)), (((4, 5), (), (6,)), ((6,), (), (5,)))),
        ((3,), (), (2,)),
    )),)
    siblings = (Call(((0,), (), (1,)), (((2,), (), (3,)),)),
                Call(((4,), (3,), (5,)), (((3,), (), (6,)),)))
    yield _directed_case('D0-wide', double, 1024, 1, ((large, 4, 0), (7, 0, large)))
    yield _directed_case('D0-wide', guarded, 256, 3,
                         ((large, 7, 3, 2, 1, 0), (large, 0, 2, 0, 1, 1)))
    yield _directed_case('L0-wide', delta, horizon, 0,
                         ((horizon-1, 1, 0, large, 5, 0), (horizon+2, 1, 0, 0, large, 3)))
    yield _directed_case('L2', nested, 4, 4,
                         ((2, 0, 3, 0, large, 1, 0), (1, 0, 1, 0, 7, 2, 0)))
    yield _directed_case('siblings', siblings, 8, 3,
                         ((1, 0, large, 0, 3, 0, 0), (0, 0, 0, 7, 1, 0, large)))


def training_cases(profile):
    cases = tuple(_cases(TRAIN_SEED))
    if profile == 'legacy':
        return cases
    seen = {case[1] for case in cases}
    return cases + tuple(case for case in _directed_cases() if case[1] not in seen)


def _batch(executable, lines):
    result = run((str(executable), '--batch'), input='\n'.join(lines)+'\n',
                 capture_output=True, text=True, encoding='utf-8', check=True, timeout=180)
    values = [json.loads(line) for line in result.stdout.splitlines()]
    if len(values) != len(lines) or any('error' in value for value in values):
        raise RuntimeError('the PGO training engine rejected its workload')
    return values


def _engine(executable, cases, db, *, representative):
    lines, queries = [], []
    programs = _batch(executable, [f'analyze {pid}' for _, pid, *_ in cases])
    for program, (_, pid, raw, horizon, stop, entries) in zip(programs, cases, strict=True):
        if program['width'] != _width(raw):
            raise RuntimeError('the PGO training program numbering differs')
        index = program['id']
        lines.append(f'analyze {pid}')
        for values in entries:
            args = ' '.join(map(str, (len(values), *values)))
            queries.extend((f'applyl0 {index} {horizon} {args}',
                            f'evaluatel0 {index} {horizon} {stop} {args}',
                            f'firstzerountil {index} {horizon} {stop} {args}'))
    lines.extend(queries*4)
    if db is not None:
        quoted = json.dumps(db.as_posix(), ensure_ascii=False)
        lines.append('save '+quoted)
    _batch(executable, lines)
    if db is not None:
        results = _batch(executable, ['load '+quoted, *[f'analyze {pid}' for _, pid, *_ in cases]])
        if [value['width'] for value in results[1:]] != [program['width'] for program in programs]:
            raise RuntimeError('the PGO training database failed to recover its programs')
        selected = cases[::8]
        requests = ' '.join(f'{pid} - - - -' for _, pid, *_ in selected)
        results = _batch(executable, [f'loadselectedlearned {len(selected)} {requests} '+quoted,
                                      *[f'analyze {pid}' for _, pid, *_ in selected]])
        if [value['width'] for value in results[1:]] != [program['width'] for program in programs[::8]]:
            raise RuntimeError('selective PGO recovery failed to recover its programs')
        if representative:
            # Exercise both restore paths, followed by a real query on the
            # restored analysis. Technical handles are local to each session.
            _, pid, _, _, _, entries = selected[0]
            values = entries[0]
            analyze = f'analyze {pid}'
            args = ' '.join(map(str, (len(values), *values)))
            for operation in ('loadselected', 'loadselectedlearned'):
                load = f'{operation} 1 {pid} - - - - {quoted}'
                identifier = _batch(executable, [load, analyze])[1]['id']
                _batch(executable, [load, analyze, f'applyl0 {identifier} 1 {args}'])


def _compiler_transport(executable, cases):
    from compiler.backends import GmpEvaluator

    # Fixed-width and wide binary frames via the same public adapter used
    # by the compiler, including a repeated block on a resident analysis.
    requests = tuple((pid, values) for _, pid, _, _, _, entries in cases
                     for values in entries for _ in range(4))
    with GmpEvaluator(executable).session() as evaluator:
        for (identifier, values), answer in zip(requests, evaluator.apply_many(requests), strict=True):
            if not isinstance(answer, tuple) or len(answer) != len(values):
                raise RuntimeError(f'the PGO compiler transport rejected PID {identifier}: {answer}')


def _console(executable, cases, directory, sqlite, *, representative):
    path = directory/'console-input.txt'
    lines = []
    if representative:
        cases = (*cases, *cases[::8])
    for _, pid, _, _, _, entries in cases:
        if representative:
            entries = tuple(row for row in entries if any(row))
        lines.extend((str(pid), *(' '.join(map(str, row)) for row in entries), ''))
    path.write_text('\n'.join(lines)+'\n', encoding='ascii')
    arguments = [str(executable), '--batch', str(path)]
    if sqlite:
        arguments.extend(('--db', str(directory/'training.sqlite')))
        # The second session exercises recovery of the first session's rows.
        run(arguments, stdout=DEVNULL, check=True, timeout=180)
    run(arguments, stdout=DEVNULL, check=True, timeout=180)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('executable', type=Path)
    parser.add_argument('--console', action='store_true')
    parser.add_argument('--sqlite', action='store_true')
    parser.add_argument('--profile', choices=PROFILES,
                        default=os.environ.get('PID_PGO_CORPUS', 'representative'),
                        help='defaults to PID_PGO_CORPUS or representative')
    args = parser.parse_args()
    if args.profile not in PROFILES:
        parser.error('PID_PGO_CORPUS must be representative or legacy')
    executable = args.executable.resolve(strict=True)
    cases = training_cases(args.profile)
    representative = args.profile == 'representative'
    start = perf_counter()
    with TemporaryDirectory(dir=executable.parent, prefix='training-') as tmp:
        directory = Path(tmp)
        if args.console:
            _console(executable, cases, directory, args.sqlite, representative=representative)
        else:
            _engine(executable, cases, directory/'training.sqlite' if args.sqlite else None,
                    representative=representative)
            if representative:
                _compiler_transport(executable, tuple(
                    case for i, case in enumerate(cases) if i % 8 == 0 or case[0] not in ('D0', 'L0', 'L1')
                ))
    print('PGO training: '+json.dumps(dict(profile=args.profile, roots=Counter(c[0] for c in cases),
                                          seconds=perf_counter()-start), sort_keys=True))


if __name__ == '__main__':
    main()
