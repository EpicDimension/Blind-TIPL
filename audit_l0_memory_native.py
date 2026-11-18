"""Requested STL/GMP allocations, metadata, shared cache and hot stability."""
from contextlib import closing
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from random import Random
import sqlite3
import subprocess

from native_test_paths import project_file

HERE = Path(__file__).resolve().parent
OUT = HERE/'build/implementation_l0_20261021'
EXE = HERE/'build/l0_memory_native/audit_l0_memory_native.exe'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exe', type=Path, default=EXE)
    parser.add_argument('--sources', type=Path, default=HERE)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--budget', type=int, action='append')
    parser.add_argument('--flat-only', action='store_true')
    args = parser.parse_args()
    output = args.output or OUT/('native_memory_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')+'.json')
    output.resolve().relative_to(HERE)
    corpus = HERE/'build/study_remaining_20261021/remaining_topology.sqlite3'
    rng = Random(202610220041)
    with closing(sqlite3.connect(corpus.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        upper = db.execute('SELECT MAX(id) FROM components').fetchone()[0]
        identifiers = sorted(rng.sample(range(1, upper+1), 128))
        records = db.execute('SELECT id,width,program_json FROM components WHERE id IN ('+
                             ','.join('?' for _ in identifiers)+') ORDER BY id', identifiers).fetchall()
    cases = []
    selected = []
    for identifier, width, text in records:
        rows = json.loads(text)
        if args.flat_only:
            from l0_flat import FlatPlan, FlatUnavailable
            try:
                FlatPlan(rows, width)
            except FlatUnavailable:
                continue
        values = tuple(rng.randrange(10) for _ in range(width))
        parts = [width, len(rows)]
        for row in rows:
            for role in row:
                parts.extend((len(role), *role))
        parts.extend(values)
        cases.append(' '.join(map(str, parts)))
        selected.append(identifier)
    profiles = []
    for budget in args.budget or (0, 1 << 16, 1 << 20, 8 << 20):
        data = str(budget)+' '+str(len(cases))+'\n'+'\n'.join(cases)+'\n'
        process = subprocess.run([str(args.exe.resolve())], input=data, text=True, capture_output=True,
                                 timeout=120, check=False)
        if process.returncode:
            raise AssertionError(process.stderr)
        record = json.loads(process.stdout)
        assert record['ledger_bytes'] <= budget, record
        assert record['hot_ledger_bytes'] == record['ledger_bytes'], record
        assert record['hot_ledger_nodes'] == record['ledger_nodes'], record
        record['hot_requested_growth_bytes'] = record['hot_requested_bytes']-record['warm_requested_bytes']
        record['payload_to_ledger_ratio'] = (record['optional_growth_requested_bytes']/record['ledger_bytes']
                                               if record['ledger_bytes'] else None)
        profiles.append(record)
        print(json.dumps(record), flush=True)
    files = ('l0_generic.cpp', 'l0_generic.hpp', 'l0_control.cpp', 'l0_control.hpp',
             'l0_calendar_detail.hpp', 'l0_flat_detail.hpp', 'l0_direct_detail.hpp',
             'l0_modular_detail.hpp', 'l0_rows_detail.hpp', 'audit_l0_memory_native.cpp')
    report = dict(format='L0-GMP-and-STL-requested-allocation-audit-v1', status='PASS',
                  created_utc=datetime.now(timezone.utc).isoformat(),
                  executable_sha256=hashlib.sha256(args.exe.read_bytes()).hexdigest(),
                  source_sha256={name: hashlib.sha256((project_file(name) if args.sources.resolve() == HERE else args.sources/name).read_bytes()).hexdigest() for name in files},
                  corpus_sha256=hashlib.sha256(corpus.read_bytes()).hexdigest(),
                  component_ids=selected, flat_only=args.flat_only, profiles=profiles,
                  caveat='Allocation requests counted in the test executable, including STL and GMP limbs. '
                  'Allocator metadata, size-class fragmentation, CRT internals and process RSS are separate. '
                  'Base includes validated programs, packed kernels, bound metadata, inputs and ledger containers. '
                  'Warm delta measures newly retained optional knowledge; no SQLite allocations occur here.')
    if output.exists():
        raise FileExistsError('memory audit reports are immutable: '+str(output))
    output.write_text(json.dumps(report, indent=2)+'\n')


if __name__ == '__main__':
    main()
