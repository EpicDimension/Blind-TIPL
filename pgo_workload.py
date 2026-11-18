"""Deterministic, small profile corpus for the native Windows build."""

import argparse
import json
from pathlib import Path
from random import Random
from subprocess import DEVNULL, run
from tempfile import TemporaryDirectory

from pid import Call, decode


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


def _batch(executable, lines):
    result = run((str(executable), '--batch'), input='\n'.join(lines)+'\n',
                 capture_output=True, text=True, encoding='utf-8', check=True, timeout=180)
    values = [json.loads(line) for line in result.stdout.splitlines()]
    if len(values) != len(lines) or any('error' in value for value in values):
        raise RuntimeError('the PGO training engine rejected its workload')
    return values


def _engine(executable, cases, db):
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


def _console(executable, cases, directory, sqlite):
    path = directory/'console-input.txt'
    lines = []
    for _, pid, _, _, _, entries in cases:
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
    args = parser.parse_args()
    executable = args.executable.resolve(strict=True)
    cases = tuple(_cases(82415304))
    with TemporaryDirectory(dir=executable.parent, prefix='training-') as tmp:
        directory = Path(tmp)
        if args.console:
            _console(executable, cases, directory, args.sqlite)
        else:
            _engine(executable, cases, directory/'training.sqlite' if args.sqlite else None)


if __name__ == '__main__':
    main()
