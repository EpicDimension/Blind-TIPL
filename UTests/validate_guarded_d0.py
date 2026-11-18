"""Reproduce the seeded guarded-D0 audit; all writes stay in this directory.

Run ``python validate_guarded_d0.py`` from any working directory.  This checks
the Python implementation independently; recorded C++ hashes identify the
frozen source revision but this validator does not execute native binaries.
"""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import sqlite3
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch

import numpy as np

from d0 import Pool
from d0_guarded import Flow
from native_test_paths import project_file
from pid import Limits, encode


HERE = Path(__file__).resolve().parents[1]
SEED = 2026101807
PROGRAMS = 520
SOURCES = ('pid.py', 'pid.c', 'pid.h', 'd0.py', 'd0_guarded.py',
           'd0_sqlite.py', 'd0_binary.py', 'd0.cpp', 'd0.hpp', 'd0_main.cpp',
           'validate_guarded_d0.py')
EXECUTED_SOURCES = tuple(name for name in SOURCES if name.endswith('.py'))


def source_hashes():
    return {name: hashlib.sha256(project_file(name).read_bytes()).hexdigest()
            for name in SOURCES}


def literal(program, values, steps):
    values = list(values)
    for _ in range(steps):
        for source, guards, targets in program:
            if all(values[g] > 0 for g in guards):
                amount = values[source[0]]
                values[source[0]] = 0
                for target in targets:
                    values[target] += amount
    return tuple(values)


def bits(values):
    return sum(1 << i for i, v in enumerate(values) if v)


def run(output):
    hashes = source_hashes()
    rng, started = random.Random(SEED), perf_counter()
    report = dict(date_utc=datetime.now(timezone.utc).isoformat(),
                  seed=SEED, programs=0, literal_evaluations=0,
                  regional_checks=0, closure_checks=0, ordered_powers=0,
                  sqlite_roundtrips=0, retained_rows_checked=0,
                  python=sys.version, numpy=np.__version__,
                  platform=platform.platform(),
                  environment=dict(python_executable=sys.executable,
                                   implementation=platform.python_implementation(),
                                   machine=platform.machine(),
                                   logical_cpus=os.cpu_count(),
                                   sqlite=sqlite3.sqlite_version),
                  source_sha256=hashes,
                  command=[sys.executable, 'validate_guarded_d0.py',
                           '--output', str(output.relative_to(HERE))],
                  scope='Python guarded L0 D0; native source hashes recorded without native execution',
                  method=dict(widths=[3, 8], exhaustive_masks_max_width=6,
                              larger_masks='zero, full and up to 36 seeded random masks',
                              steps=[0, 1, 2, 11, 47],
                              positive_input_bits=[65, 134],
                              oracle='independent instruction interpreter',
                              recovery='new Pool; state, successor and invariant replay blocked',
                              regions='all accepted masks for each reached leaf, widths <= 6'))
    limits = Limits(max_depth=0, max_deltas=0)
    build = HERE/'build'
    build.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=build) as folder:
        path = Path(folder)/'audit.sqlite'
        for trial in range(PROGRAMS):
            n = rng.randrange(3, 9)
            program = [((0,), (n-1,), (1,))]
            for _ in range(rng.randrange(4, 25)):
                names = list(range(n))
                rng.shuffle(names)
                source = names.pop()
                ng = rng.randrange(1+min(2, len(names)))
                guards, names = tuple(names[:ng]), names[ng:]
                nt = rng.randrange(1+min(2, len(names)))
                program.append(((source,), guards, tuple(names[:nt])))
            mentioned = {v for inst in program for role in inst for v in role}
            for missing in sorted(set(range(n))-mentioned):
                program.append(((0,), (missing,), (1,)))
            program = tuple(program)
            pid, mapping = encode(program, limits=limits)
            ordered = [0]*n
            for old, new in mapping.items():
                ordered[new] = old
            pool = Pool()
            engine = pool.cook(pid, limits)
            masks = range(1 << n) if n <= 6 else sorted(set(
                [0, (1 << n)-1]+[rng.randrange(1 << n) for _ in range(36)]))
            retained = []
            for mask in masks:
                raw = tuple((rng.randrange(1, 31)+(1 << rng.randrange(65, 135)))
                            if mask & (1 << i) else 0 for i in range(n))
                values = tuple(raw[i] for i in ordered)
                for steps in (0, 1, 2, 11, 47):
                    expected = literal(program, raw, steps)
                    expected = tuple(expected[i] for i in ordered)
                    actual = engine.apply(values, steps)
                    assert actual == expected, ('apply', trial, mask, steps, actual, expected)
                    assert engine.mask_after(bits(values), steps) == bits(expected)
                    report['literal_evaluations'] += 1
                if mask in (0, (1 << n)-1) or rng.randrange(18) == 0:
                    steps = rng.randrange(1, 25)
                    matrix = engine.power_for(bits(values), steps)
                    actual = tuple(sum(int(matrix[i, j])*values[j] for j in range(n)) for i in range(n))
                    expected = literal(program, raw, steps)
                    assert actual == tuple(expected[i] for i in ordered), ('power', trial, mask, steps)
                    report['ordered_powers'] += 1
                if len(retained) < 3:
                    retained.append((values, engine.apply(values, 47)))
            # Verify the entire saved region, not just the branch's witness.
            if n <= 6:
                decoded = engine.flow.program
                for leaf in set(engine.flow._resolved.values()):
                    certificate = engine.flow._invariant(leaf)
                    for mask in range(1 << n):
                        if not leaf.facts.accepts(mask):
                            continue
                        values = tuple(i+2 if mask & (1 << i) else 0 for i in range(n))
                        expected = literal(decoded, values, 1)
                        actual = tuple(sum(c*values[j] for j, c in row) for row in leaf.rows)
                        assert actual == expected, ('region', trial, mask)
                        report['regional_checks'] += 1
                        if certificate:
                            assert leaf.facts.accepts(bits(expected)), ('certificate', trial, mask)
                            report['closure_checks'] += 1
            live_rows = {s.rows for s in engine.flow._states.values()}
            live_rows.update(rows for _, rows, _ in engine.flow._aliases)
            assert set(pool._guard_rows) == live_rows, ('unreferenced rows', trial)
            report['retained_rows_checked'] += len(live_rows)
            pool.save(path)
            with (patch.object(Flow, '_state', side_effect=AssertionError('load replay')),
                  patch.object(Flow, 'successor', side_effect=AssertionError('edge replay')),
                  patch.object(Flow, '_invariant', side_effect=AssertionError('proof replay'))):
                restored = Pool(path)
                other = restored.cook(pid, limits)
            for values, expected in retained:
                assert other.apply(values, 47) == expected, ('sqlite', trial)
            assert other.flow.stats() == engine.flow.stats(), ('warm knowledge', trial)
            report['sqlite_roundtrips'] += 1
            path.unlink()
            report['programs'] += 1
            if trial % 100 == 99:
                print('completed', trial+1, 'seconds', round(perf_counter()-started, 3), flush=True)
    ending_hashes = source_hashes()
    changed = [name for name in SOURCES if ending_hashes[name] != hashes[name]]
    if any(name in EXECUTED_SOURCES for name in changed):
        raise RuntimeError('executed Python sources changed during the audit: '+', '.join(changed))
    report['source_sha256'] = ending_hashes
    report['hash_capture'] = 'executed Python unchanged; nonexecuted C/C++ context captured at completion'
    report['nonexecuted_sources_changed_during_audit'] = changed
    report['elapsed_seconds'] = round(perf_counter()-started, 6)
    report['status'] = 'PASS'
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(report, indent=2), flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', default='Information/guarded_d0_audit.json')
    args = parser.parse_args()
    if not __debug__:
        parser.error('run without -O or -OO: audit assertions must be enabled')
    output = (HERE/args.output).resolve()
    if not output.is_relative_to(HERE):
        parser.error('--output must stay inside the repository')
    run(output)


if __name__ == '__main__':
    main()
