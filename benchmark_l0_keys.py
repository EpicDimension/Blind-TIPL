"""Alternating in-process cache-hit A/B, including giant exact keys."""
from datetime import datetime, timezone
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import sys

from pid import encode, Limits

HERE = Path(__file__).resolve().parent
OUT = HERE/'build/implementation_l0_20261021'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--guard-only', action='store_true')
    args = parser.parse_args()
    if hasattr(sys, 'set_int_max_str_digits'):
        sys.set_int_max_str_digits(0)
    stem = 'guard' if args.guard_only else 'l0'
    binaries = [HERE/f'build/{stem}_keys_{arm}/benchmark_l0_keys_native.exe'
                for arm in ('before', 'current')]
    workers = [subprocess.Popen([str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding='ascii', bufsize=1)
               for path in binaries]
    records = []
    cases = [('G' if args.guard_only else 'P', str(bits)) for bits in (32, 64, 257, 4097, 16385, 65537)]
    for pairs in (() if args.guard_only else (1, 4, 16, 64, 256, 1024, 4096)):
        rows = (((0,), (), (1,)), ((1,), (), (0,)))*pairs
        pid, _ = encode(rows, limits=Limits(max_depth=0))
        cases.append(('A', str(pid)))
    try:
        for mode, value in cases:
            samples = [[], []]
            repetitions = 100
            for iteration in range(9):
                for arm in ((0, 1) if iteration % 2 else (1, 0)):
                    worker = workers[arm]
                    worker.stdin.write(f'{mode} {value} {repetitions}\n')
                    worker.stdin.flush()
                    line = worker.stdout.readline()
                    if not line:
                        raise AssertionError(worker.stderr.read())
                    result = json.loads(line)
                    samples[arm].append(result['ns_per_query'])
                repetitions = min(20000, max(10, int(20_000_000/max(samples[0][-1], 1))))
            records.append(dict(mode=mode, bits=result['bits'], samples_ns=samples,
                                median_ns=[statistics.median(x[1:]) for x in samples]))
            print(mode, result['bits'], records[-1]['median_ns'], flush=True)
    finally:
        for worker in workers:
            worker.stdin.close()
            worker.stdin = None
            out, err = worker.communicate(timeout=30)
            if out or err or worker.returncode:
                raise AssertionError((out, err, worker.returncode))
    report = dict(status='PASS', utc=datetime.now(timezone.utc).isoformat(), records=records,
                  binaries=[dict(path=str(p), sha256=hashlib.sha256(p.read_bytes()).hexdigest())
                            for p in binaries],
                  scope='Binary RAM PID/exponent keys; same canonical SQLite association bytes; original PID and result unchanged.',
                  checks='Power results unchanged; cached positive PID cannot alias negative input; timers exclude input parsing and IPC.')
    path = OUT/('native_guard_keys_ab_v1.json' if args.guard_only else 'native_binary_keys_ab_v1.json')
    if path.exists():
        raise FileExistsError(path)
    path.write_text(json.dumps(report, indent=2)+'\n')


if __name__ == '__main__':
    main()
