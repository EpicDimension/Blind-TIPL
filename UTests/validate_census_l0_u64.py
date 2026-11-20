"""Independent Python checks for the uint64-tail census tooling and SQLite weights."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import random
import sqlite3
import struct
import subprocess
from time import perf_counter

from d0 import Pool
from pid import Limits, decode

HERE = Path(__file__).resolve().parents[1]
BASE = (1 << 64)-(1 << 25)
SPAN = 1 << 25
L0 = Limits(max_depth=0)


def key(width, rows):
    data = bytearray((1, width, len(rows)))
    for row in rows:
        for role in row:
            data.append(len(role))
            data.extend(role)
    return bytes(data)


def run(executable, database=None, samples=2000, output=None):
    executable = Path(executable).resolve()
    begin = perf_counter()
    rng = random.Random(202611051433)
    offsets = {0, 1, 2, 3, SPAN-4, SPAN-3, SPAN-2, SPAN-1}
    offsets.update(rng.randrange(SPAN) for _ in range(samples))
    chunks = []
    signatures = {}
    db = None
    if database is not None:
        db = sqlite3.connect(Path(database).resolve().as_uri()+'?mode=ro', uri=True)
        chunks = db.execute('SELECT offset,count,map2bit,memberships,report_json FROM chunks ORDER BY offset').fetchall()
        for start, count, _, _, _ in chunks:
            offsets.update((start, start+count-1))
        if chunks:
            for _ in range(samples):
                start, count, _, _, _ = rng.choice(chunks)
                offsets.add(start+rng.randrange(count))
        signatures = dict(db.execute('SELECT id,key FROM signatures'))
    requested = sorted(offsets)
    counts = Counter()
    pool = Pool()
    for start in range(0, len(requested), 128):
        selection = requested[start:start+128]
        text = subprocess.check_output([str(executable), '--inspect']+[str(BASE+offset) for offset in selection], text=True)
        records = [json.loads(line) for line in text.splitlines()]
        assert len(records) == len(selection)
        for offset, record in zip(selection, records):
            number = BASE+offset
            rows = decode(number, limits=L0)
            assert record['pid'] == str(number) and record['offset'] == offset
            assert record['program'] == [[list(role) for role in row] for row in rows], number
            analysis = pool.analyze(number, L0)
            assert record['complete'] == analysis.complete and record['available'] == analysis.available, number
            expected = Counter(key(part.word.width, part.word.program).hex() for part in analysis.parts if not part.word.supported)
            assert Counter(word['key'] for word in record['pending_words']) == expected, number
            if record['prefilter_code'] < 3:
                assert analysis.complete, number
                counts['positive_prefilter'] += 1
            counts['decoded_and_analyzed'] += 1
            if db is not None:
                for chunk_start, count, data, memberships, _ in chunks:
                    if chunk_start <= offset < chunk_start+count:
                        local = offset-chunk_start
                        status = data[local//4] >> (2*(local%4)) & 3
                        assert (status < 2) == analysis.complete, number
                        if not analysis.complete:
                            membership = {at: sid for at, sid in struct.iter_unpack('<II', memberships)}
                            ids = struct.unpack('<'+'I'*(len(signatures[membership[offset]])//4), signatures[membership[offset]])
                            actual_keys = {db.execute('SELECT key FROM pending_words WHERE id=?', (wid,)).fetchone()[0].hex() for wid in ids}
                            assert actual_keys == set(expected), number
                        counts['map_and_signature'] += 1
                        break
        pool = Pool()
    if db is not None:
        aggregate = Counter()
        previous = None
        for start, count, data, memberships, raw in chunks:
            assert previous is None or start >= previous
            previous = start+count
            report = json.loads(raw)
            assert report['offset'] == start and report['count'] == count
            status = Counter(data[i//4] >> (2*(i%4)) & 3 for i in range(count))
            assert status[0]+status[1] == report['complete']
            assert status[2]+status[3] == report['incomplete']
            assert len(memberships)//8 == report['incomplete'] and len(memberships)%8 == 0
            if count%4:
                assert data[-1] >> (2*(count%4)) == 0
            for at, sid in struct.iter_unpack('<II', memberships):
                assert start <= at < start+count and sid in signatures
                assert (data[(at-start)//4] >> (2*((at-start)%4)) & 3) >= 2
            aggregate.update({name: report[name] for name in ('count', 'complete', 'incomplete', 'pending_component_occurrences')})
        assert db.execute('SELECT COALESCE(SUM(weight),0) FROM signatures').fetchone()[0] == aggregate['incomplete']
        assert db.execute('SELECT COALESCE(SUM(weight_occurrences),0) FROM pending_words').fetchone()[0] == aggregate['pending_component_occurrences']
        pid_weights = 0
        for raw, weight in db.execute('SELECT key,weight FROM signatures'):
            assert raw and len(raw)%4 == 0
            ids = struct.unpack('<'+'I'*(len(raw)//4), raw)
            assert tuple(sorted(set(ids))) == ids
            pid_weights += weight*len(ids)
        assert db.execute('SELECT COALESCE(SUM(pid_weight),0) FROM pending_words').fetchone()[0] == pid_weights
        counts.update({'database_count': aggregate['count'], 'database_incomplete': aggregate['incomplete']})
        db.close()
    report = dict(status='PASS', created_utc=datetime.now(timezone.utc).isoformat(),
                  seed=202611051433, counts=dict(counts), seconds=perf_counter()-begin,
                  executable=str(executable), executable_sha256=hashlib.sha256(executable.read_bytes()).hexdigest(),
                  note='Independent Python decoder/production classifier and exact map/signature/weight invariants. Samples do not establish density.')
    if output is not None:
        output = Path(output).resolve()
        output.relative_to(HERE)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report, indent=2), flush=True)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--executable', type=Path, default=HERE/'build/census-l0-u64/census_l0_u64.exe')
    parser.add_argument('--database', type=Path)
    parser.add_argument('--samples', type=int, default=2000)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    run(args.executable, args.database, args.samples, args.output)
