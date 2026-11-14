"""Matrix identity lookup: alternate frozen/current engines, count live bytes."""
from datetime import datetime, timezone
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import subprocess

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--sqlite', action='store_true')
    parser.add_argument('--support', action='store_true')
    args = parser.parse_args()
    suffix = '_sqlite' if args.sqlite else ''
    stem = 'support' if args.support else 'matrix'
    binaries = [HERE/f'build/{stem}_intern_{arm}{suffix}/audit_matrix_intern_native.exe'
                for arm in ('before', 'current')]
    workers = [subprocess.Popen([str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, encoding='ascii', bufsize=1)
               for path in binaries]
    records = []
    try:
        for n in ((4, 8, 16, 64, 257, 512) if args.support else (4, 8, 16)):
            for bits in ((0,) if args.support else (1, 64, 257, 4097)):
                count, repetitions = ((16, 8) if n > 64 else (128, 32)) if args.support else ((64, 8) if bits > 1024 else (128, 32))
                samples = [[], []]
                for round_ in range(7):
                    for arm in ((0, 1) if round_ % 2 == 0 else (1, 0)):
                        worker = workers[arm]
                        worker.stdin.write(f'{n} {bits} {count} {repetitions}\n')
                        worker.stdin.flush()
                        line = worker.stdout.readline()
                        if not line:
                            raise AssertionError(worker.stderr.read())
                        answer = json.loads(line)
                        assert answer['hot_growth_bytes'] == 0, answer
                        samples[arm].append(answer)
                record = dict(n=n, bits=bits, count=count, samples=samples)
                for key in ('cold_ns', 'hot_ns', 'retained_bytes'):
                    values = [statistics.median(x[key] for x in group) for group in samples]
                    record[key] = dict(before=values[0], current=values[1], ratio=values[1]/values[0])
                records.append(record)
                print(n, bits, 'cold', round(record['cold_ns']['ratio'], 3),
                      'hot', round(record['hot_ns']['ratio'], 3),
                      'RAM', round(record['retained_bytes']['ratio'], 3), flush=True)
    finally:
        for worker in workers:
            worker.stdin.close()
        for worker in workers:
            worker.wait(timeout=30)
            if worker.returncode:
                raise AssertionError(worker.stderr.read())
    report = dict(status='PASS', support=args.support, sqlite_build=args.sqlite, utc=datetime.now(timezone.utc).isoformat(), records=records,
                  binaries=[dict(path=str(p), sha256=hashlib.sha256(p.read_bytes()).hexdigest())
                            for p in binaries],
                  scope='Requested live C++ and GMP bytes; no CRT/RSS/SQLite. Timers exclude IPC. '
                        'Unique inserts then identical matrix lookups; retained identities and no hot growth asserted.')
    path = HERE/f'build/implementation_l0_20261021/native_{stem}_intern_ab{suffix}_v1.json'
    if path.exists():
        raise FileExistsError(path)
    path.write_text(json.dumps(report, indent=2)+'\n')


if __name__ == '__main__':
    main()
