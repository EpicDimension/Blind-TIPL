"""Interleaved cold/hot exact-power A/B with an independent modular oracle."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from random import Random
import subprocess
import time

HERE = Path(__file__).resolve().parent
PRIMES = (1000003, 1000033, 1000037)


def mm(a, b, p):
    n = len(a)
    return tuple(tuple(sum(a[i][k]*b[k][j] for k in range(n)) % p
                       for j in range(n)) for i in range(n))


def checksum(matrix, count, p):
    n = len(matrix)
    a = tuple(tuple(x % p for x in row) for row in matrix)
    r = tuple(tuple(int(i == j) for j in range(n)) for i in range(n))
    while count:
        if count & 1:
            r = mm(r, a, p)
        count >>= 1
        if count:
            a = mm(a, a, p)
    digest = 0
    for row in r:
        for value in row:
            digest = (digest*257+value) % p
    return digest


def cases(max_bits, controls):
    rng = Random(202610220055)
    for n in ((2, 3, 4, 5, 6, 7) if controls else (4, 5, 6)):
        for bits in (1, 8, 64, 257, 4097):
            scale = (1 << (bits-1))+int(bits > 1)
            shapes = {
                'dense': tuple(tuple(scale+rng.randrange(2) for _ in range(n)) for _ in range(n)),
                'sparse_cycle': tuple(tuple((scale if i == j else int(j == (i+1) % n))
                                            for j in range(n)) for i in range(n)),
                'diagonal': tuple(tuple(scale+rng.randrange(2) if i == j else 0
                                       for j in range(n)) for i in range(n)),
                'upper': tuple(tuple(scale if i == j else int(j == i+1)
                                    for j in range(n)) for i in range(n)),
            }
            if bits == 1:
                shapes['periodic'] = tuple(tuple(int(j == (i+1) % (n-1)) if i < n-1
                                                else int(j == i) for j in range(n)) for i in range(n))
                a = tuple(tuple(int(i == j) for j in range(n)) for i in range(n))
                for pc in range(n+2):
                    source = rng.randrange(n)
                    targets = rng.sample([i for i in range(n) if i != source], min(2, n-1))
                    a = tuple((0,)*n if i == source else
                              tuple(x+y for x, y in zip(a[i], a[source])) if i in targets else a[i]
                              for i in range(n))
                shapes['real_transfers'] = a
            for name, matrix in shapes.items():
                for count in (16, 64, 256, 4096, 65536):
                    # Nonnegative row-sum bound, including wide coefficients.
                    row_bits = max(sum(row).bit_length() for row in matrix)
                    if row_bits*count > max_bits:
                        continue
                    yield dict(name=f'{name}/n{n}/b{bits}/t{count}', n=n,
                               shape=name, coefficient_bits=bits, T=count, matrix=matrix)


class Worker:
    def __init__(self, path):
        self.path = path.resolve()
        self.sha = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.p = subprocess.Popen([str(self.path)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, encoding='ascii', bufsize=1)

    def query(self, case, repetitions):
        text = f'{case["n"]} {case["T"]} {repetitions} '+\
               ' '.join(str(value) for row in case['matrix'] for value in row)
        self.p.stdin.write(text+'\n')
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        if not line:
            raise AssertionError((case['name'], self.p.poll(), self.p.stderr.read()))
        return json.loads(line)

    def close(self):
        self.p.stdin.close()
        self.p.stdin = None
        out, err = self.p.communicate(timeout=30)
        if out or err or self.p.returncode:
            raise AssertionError((out, err, self.p.returncode))
        assert self.sha == hashlib.sha256(self.path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--baseline', default='build/small_power_benchmark_initial/benchmark_small_power_native.exe')
    parser.add_argument('--candidate', default='build/small_power_benchmark/benchmark_small_power_native.exe')
    parser.add_argument('--output', required=True)
    parser.add_argument('--max-bits', type=int, default=1048576)
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--controls', action='store_true')
    args = parser.parse_args()
    path = (HERE/args.output).resolve()
    if not path.is_relative_to(HERE) or path.exists():
        raise ValueError('new output must remain inside the repository')
    workers = [Worker(HERE/args.baseline), Worker(HERE/args.candidate)]
    records, started = [], time.perf_counter()
    try:
        for index, case in enumerate(cases(args.max_bits, args.controls)):
            expected = [checksum(case['matrix'], case['T'], prime) for prime in PRIMES]
            samples = [[], []]
            repetitions = 1
            for iteration in range(args.rounds):
                for arm in ((0, 1) if (index+iteration) % 2 else (1, 0)):
                    answer = workers[arm].query(case, repetitions)
                    assert answer['digest'] == expected, (case['name'], arm, answer, expected)
                    samples[arm].append(answer)
                repetitions = min(1000, max(1, int(2_000_000/max(samples[1][-1]['hot_apply_ns'], 1))))
            records.append(dict(**{k: v for k, v in case.items() if k != 'matrix'}, samples=samples))
            if (index+1) % 25 == 0:
                print(index+1, case['name'], round(time.perf_counter()-started, 2), 's', flush=True)
                path.write_text(json.dumps(dict(status='RUNNING', records=records), indent=2)+'\n')
    finally:
        for worker in workers:
            worker.close()
    report = dict(status='PASS', utc=datetime.now(timezone.utc).isoformat(),
                  wall_seconds=time.perf_counter()-started,
                  binaries=[dict(path=str(w.path), sha256=w.sha) for w in workers],
                  oracle='Independent modular binary matrix powers under three primes; exact differential tests are separate.',
                  measurement='Cold construction and first power separately; hot in-process apply; alternating arms and bounded batches.',
                  records=records)
    path.write_text(json.dumps(report, indent=2)+'\n')
    print('PASS', len(records), report['wall_seconds'], flush=True)


if __name__ == '__main__':
    main()
