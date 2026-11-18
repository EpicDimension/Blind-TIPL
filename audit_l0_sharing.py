"""Measure duplicate retained forms and clocks before changing storage."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from random import Random
import sqlite3
import subprocess

from native_test_paths import project_file

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--budget', type=int, default=8 << 20)
    parser.add_argument('--flat-only', action='store_true')
    args = parser.parse_args()
    output = args.output or HERE/'build/implementation_l0_20261021/validation/native_sharing_initial.json'
    output.resolve().relative_to(HERE)
    if output.exists():
        raise FileExistsError(output)
    corpus = HERE/'build/study_remaining_20261021/remaining_topology.sqlite3'
    exe = HERE/'build/l0_sharing_native/audit_l0_sharing_native.exe'
    rng = Random(202610220041)
    with closing(sqlite3.connect(corpus.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        upper = db.execute('SELECT MAX(id) FROM components').fetchone()[0]
        ids = sorted(rng.sample(range(1, upper+1), 128))
        records = db.execute('SELECT id,width,program_json FROM components WHERE id IN ('+
                             ','.join('?' for _ in ids)+') ORDER BY id', ids).fetchall()
    cases, selected = [], []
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
    data = f'{args.budget} {len(cases)}\n'+'\n'.join(cases)+'\n'
    result = subprocess.run([str(exe)], input=data, text=True, capture_output=True, timeout=120)
    if result.returncode:
        raise AssertionError(result.stderr)
    measured = json.loads(result.stdout)
    rows = measured['rows']
    # Shared row handles replace each inline std::vector (24B) by shared_ptr
    # (16B). A pool uses one 64B map node and one 24B shared ownership header
    # per unique row. This estimate intentionally includes binary key copies.
    rows['interned_projection_bytes'] = (16*rows['occurrences'] +
        rows['unique_requested_bytes'] + 88*rows['unique_values'] + rows['binary_key_bytes'])
    rows['projected_saved_bytes'] = rows['requested_bytes']-rows['interned_projection_bytes']
    files = ('l0_generic.cpp', 'l0_generic.hpp', 'l0_calendar_detail.hpp',
             'l0_flat_detail.hpp', 'l0_direct_detail.hpp', 'l0_modular_detail.hpp',
             'l0_rows_detail.hpp', 'audit_l0_sharing_native.cpp')
    report = dict(format='L0-retained-value-sharing-audit-v1', status='PASS',
        created_utc=datetime.now(timezone.utc).isoformat(),
        exe_sha256=hashlib.sha256(exe.read_bytes()).hexdigest(),
        source_sha256={name: hashlib.sha256(project_file(name).read_bytes()).hexdigest() for name in files},
        corpus_sha256=hashlib.sha256(corpus.read_bytes()).hexdigest(),
        component_ids=selected, flat_only=args.flat_only, measured=measured,
        caveat='Only retained Matrix/reader/trie/Clock vectors are scanned, once per address. '
               'Overlapping Matrix/Clock/trie totals must not be summed. Row projection is '
               'an allocation estimate before implementation; it is not a hard RAM bound.')
    output.write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps(measured), flush=True)


if __name__ == '__main__':
    main()
