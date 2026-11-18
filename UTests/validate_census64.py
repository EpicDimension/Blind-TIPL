"""Read-only, independent full-census accounting and row-certificate checks.

Absolute uint64 PIDs remain decimal TEXT; all numeric offsets fit SQLite int64.
This validates recorded proofs, not unbounded execution by sampling.
"""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import argparse
from array import array
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import struct
from time import perf_counter

HERE = Path(__file__).resolve().parents[1]
BASE, SPAN = (1 << 64)-(1 << 25), 1 << 25


def decode_key(raw):
    assert len(raw) >= 3 and raw[0] == 1
    width, count, at, rows = raw[1], raw[2], 3, []
    assert width and count
    for _ in range(count):
        row = []
        for role in range(3):
            size = raw[at]
            at += 1
            assert size <= 2 and (role != 0 or size)
            values = tuple(raw[at:at+size])
            at += size
            assert len(values) == size and tuple(sorted(set(values))) == values
            assert all(value < width for value in values)
            row.append(values)
        assert len(set(sum(row, ()))) == sum(map(len, row))
        rows.append(tuple(row))
    assert at == len(raw)
    assert set(sum((sum(row, ()) for row in rows), ())) == set(range(width))
    return width, tuple(rows)


def verify_rows(rows, width, kind, first, second):
    assert kind in range(5)
    if kind == 0:
        assert not first and not second
        return
    assert len(first) == width and all(type(w) is int and w >= 0 for w in first)
    if kind == 4:
        assert len(second) == width and all(type(w) is int and w >= 0 for w in second)
    else:
        assert not second
    if kind == 2:
        assert all(first[v] >= 1 for sources, _, _ in rows for v in sources)
    for sources, _, targets in rows:
        loss = sum(first[v] for v in sources)-sum(first[v] for v in targets)
        assert loss >= int(kind == 1 and len(sources) == 2)
        if kind == 3 and len(sources) == 2:
            assert sum(first[v] for v in sources) >= 1
        if kind == 4:
            assert (sum(second[v] for v in sources)-sum(second[v] for v in targets)
                    +sum(first[v] for v in sources)) >= 0
            if len(sources) == 2:
                assert sum(second[v] for v in sources) >= 1


def run(database, output):
    begin = perf_counter()
    database, output = Path(database).resolve(), Path(output).resolve()
    output.relative_to(HERE)
    assert database != output
    db = sqlite3.connect(database.as_uri()+'?mode=ro', uri=True)
    db.execute('PRAGMA busy_timeout=60000')
    metadata = dict(db.execute('SELECT key,value FROM metadata'))
    assert metadata['start_inclusive'] == str(BASE)
    assert metadata['stop_exclusive'] == str(1 << 64)
    nw, mw = db.execute('SELECT COUNT(*),MAX(id) FROM pending_words').fetchone()
    ns, ms = db.execute('SELECT COUNT(*),MAX(id) FROM signatures').fetchone()
    assert nw and ns and mw < 4*nw+1024 and ms < 4*ns+1024
    kinds = bytearray([255])*(mw+1)
    word_pid = array('Q', [0])*(mw+1)
    signature_seen = array('Q', [0])*(ms+1)
    signature_min = array('I', [SPAN])*(ms+1)
    domains, weighted_domains, nrows = Counter(), Counter(), 0
    query = ('SELECT w.id,w.key,w.width,w.ndeltas,w.program_json,w.min_pid,'
             'w.pid_weight,d.proof_kind,d.global_proof,d.weights_json,d.weights2_json '
             'FROM pending_words w JOIN word_domains d ON d.word_id=w.id ORDER BY w.id')
    checked = 0
    for wid, raw, width, ndelta, program, minimum, weight, kind, global_proof, a, b in db.execute(query):
        actual_width, rows = decode_key(raw)
        assert width == actual_width and ndelta == sum(len(row[0]) == 2 for row in rows)
        assert rows == tuple(tuple(tuple(role) for role in row) for row in json.loads(program))
        assert type(minimum) is str and BASE <= int(minimum) < BASE+SPAN
        assert weight > 0 and kinds[wid] == 255
        assert global_proof == int(kind in (1, 2))
        verify_rows(rows, width, kind, json.loads(a), json.loads(b))
        kinds[wid] = kind
        domains[kind] += 1
        weighted_domains[kind] += weight
        nrows += len(rows)
        checked += 1
        if checked % 100000 == 0:
            print(json.dumps(dict(status='VERIFY_ROWS', words=checked, seconds=perf_counter()-begin)), flush=True)
    assert checked == nw
    total, pending, occurrences, cursor, nchunks = 0, 0, 0, 0, 0
    for offset, count, data, membership, raw in db.execute('SELECT offset,count,map2bit,memberships,report_json FROM chunks ORDER BY offset'):
        assert offset == cursor and count > 0 and count <= SPAN-offset
        assert len(data) == (count+3)//4 and len(membership) % 8 == 0
        status = Counter()
        for value, frequency in Counter(data).items():
            for shift in (0, 2, 4, 6):
                status[(value >> shift) & 3] += frequency
        if count % 4:
            assert data[-1] >> (2*(count % 4)) == 0
            status[0] -= 4-count % 4
        row = json.loads(raw)
        assert row['offset'] == offset and row['count'] == count
        assert row['complete'] == status[0]+status[1]
        assert row['incomplete'] == status[2]+status[3] == len(membership)//8
        last = offset-1
        for at, sid in struct.iter_unpack('<II', membership):
            assert last < at < offset+count and 0 < sid <= ms
            assert (data[(at-offset)//4] >> (2*((at-offset)%4))) & 3 >= 2
            signature_seen[sid] += 1
            signature_min[sid] = min(signature_min[sid], at)
            last = at
        total += count
        pending += row['incomplete']
        occurrences += row['pending_component_occurrences']
        cursor += count
        nchunks += 1
    assert cursor == SPAN
    pid_global, seen_signatures, max_signature_size = 0, 0, 0
    for sid, raw, weight, minimum in db.execute('SELECT id,key,weight,min_offset FROM signatures'):
        assert len(raw) and len(raw) % 4 == 0
        ids = struct.unpack('<'+'I'*(len(raw)//4), raw)
        assert tuple(sorted(set(ids))) == ids
        assert signature_seen[sid] == weight and signature_min[sid] == minimum
        assert all(0 < wid <= mw and kinds[wid] != 255 for wid in ids)
        for wid in ids:
            word_pid[wid] += weight
        if all(kinds[wid] in (1, 2) for wid in ids):
            pid_global += weight
        max_signature_size = max(max_signature_size, len(ids))
        seen_signatures += 1
    assert seen_signatures == ns
    for wid, pid_weight, count in db.execute('SELECT id,pid_weight,weight_occurrences FROM pending_words'):
        assert word_pid[wid] == pid_weight and count >= pid_weight
        if occurrences == pending and max_signature_size == 1:
            assert count == pid_weight
    assert sum(signature_seen) == pending
    assert db.execute('SELECT SUM(weight_occurrences) FROM pending_words').fetchone()[0] == occurrences
    assert db.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
    db.close()
    report = dict(status='PASS', created_utc=datetime.now(timezone.utc).isoformat(),
                  identity=metadata['identity'], database=str(database), total_pid=total,
                  legacy_pending_pid=pending, legacy_complete_pid=total-pending,
                  chunks=nchunks, unique_pending_words=nw, signatures=ns,
                  max_pending_words_per_signature=max_signature_size,
                  row_certificates_checked=nw, original_rows_checked=nrows,
                  proof_kind_words=dict(domains), proof_kind_pid_weights=dict(weighted_domains),
                  globally_certified_pending_pid=pid_global, without_global_decision_pid=pending-pid_global,
                  all_signature_weights_and_minima_checked=True, all_word_pid_weights_checked=True,
                  seconds=perf_counter()-begin,
                  validator_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  caveat='NONE means no stored certificate; it is not an infeasibility proof. This audit does not enumerate numeric trajectories.')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report), flush=True)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database', type=Path)
    parser.add_argument('--output', type=Path, default=HERE/'build/census64_20261105/independent_full_validation.json')
    arguments = parser.parse_args()
    run(arguments.database, arguments.output)
