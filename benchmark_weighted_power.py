"""Exact weighted column graphs: first power and hot apply, independent residues."""
from datetime import datetime, timezone
import argparse
import json
from pathlib import Path
from random import Random
import statistics
import time

from benchmark_small_power_sweep import Worker, checksum, PRIMES

HERE = Path(__file__).resolve().parent


def cases():
    rng = Random(2026102240)
    for n in range(4, 17):
        for bits in (1, 64, 257):
            for sample in range(4):
                destinations = [rng.randrange(-1, n) for _ in range(n)]
                if sample == 0:
                    destinations = [(j+1) % n for j in range(n)]
                weights = [1 if bits == 1 else (1 << (bits-1))+rng.randrange(1, 32)
                           for _ in range(n)]
                matrix = tuple(tuple(weights[j] if destinations[j] == i else 0
                                     for j in range(n)) for i in range(n))
                for T in (64, 257, 1024, 4096, 65536):
                    if bits*T > 2_000_000:
                        continue
                    yield dict(name=f'weighted/n{n}/b{bits}/s{sample}/t{T}', n=n,
                               coefficient_bits=bits, T=T, matrix=matrix)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--candidate', default='build/weighted_power_current/benchmark_small_power_native.exe')
    parser.add_argument('--output', default='build/implementation_l0_20261021/native_weighted_power_ab_v1.json')
    args = parser.parse_args()
    path = (HERE/args.output).resolve()
    if not path.is_relative_to(HERE):
        raise ValueError('output must remain inside the repository')
    if path.exists():
        raise FileExistsError(path)
    workers = [Worker(HERE/'build/small_power_benchmark_v2/benchmark_small_power_native.exe'),
               Worker(HERE/args.candidate)]
    records, started = [], time.perf_counter()
    try:
        for index, case in enumerate(cases()):
            expected = [checksum(case['matrix'], case['T'], p) for p in PRIMES]
            samples = [[], []]
            for round_ in range(5):
                for arm in ((0, 1) if (index+round_) % 2 else (1, 0)):
                    answer = workers[arm].query(case, 32)
                    assert answer['digest'] == expected, (case['name'], arm)
                    samples[arm].append(answer)
            record = dict(**{k: v for k, v in case.items() if k != 'matrix'}, samples=samples)
            for key in ('cook_ns', 'power_ns', 'hot_apply_ns', 'products'):
                values = [statistics.median(s[key] for s in group) for group in samples]
                record[key] = dict(before=values[0], current=values[1],
                                   ratio=values[1]/values[0] if values[0] else None)
            records.append(record)
            if not (index+1) % 100:
                path.write_text(json.dumps(dict(status='RUNNING', records=records), indent=2)+'\n')
                print(index+1, round(time.perf_counter()-started, 1), 'seconds', flush=True)
    finally:
        for worker in workers:
            worker.close()
    report = dict(status='PASS', utc=datetime.now(timezone.utc).isoformat(),
                  seconds=time.perf_counter()-started, records=records,
                  binaries=[dict(path=str(w.path), sha256=w.sha) for w in workers],
                  caveat='Power timer isolates algorithm. Cooking also includes newer binary-key changes. '
                         'Residues under three primes checked independently; separate exact integer/SQLite tests.')
    path.write_text(json.dumps(report, indent=2)+'\n')
    print('PASS', len(records), report['seconds'], flush=True)


if __name__ == '__main__':
    main()
