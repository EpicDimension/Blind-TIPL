"""Pair public state, combined STOP and bounded date on a shared literal corpus."""
from native_test_paths import ensure_test_paths
ensure_test_paths()

from argparse import ArgumentParser
from dataclasses import asdict, dataclass
from hashlib import sha256
from json import dumps, loads
from math import ceil
from pathlib import Path
from random import Random
from statistics import median
from subprocess import run
from time import perf_counter_ns
import tracemalloc

from d0 import Pool
from pid import Limits, decode, translate
from test_hierarchy import INDEPENDENT, NESTED_GUARD, fixture, literal_hierarchy
from test_l0_total_regression import literal, normalize_status


@dataclass(frozen=True)
class Case:
    group: str
    pid: int
    values: tuple
    horizon: int
    stop: int
    depth: int | None = None

    def oracle(self):
        limits = Limits(max_depth=self.depth)
        program = decode(self.pid, limits=limits)
        if self.depth == 0:
            state = literal(program, self.values, self.horizon).values
            stopped = literal(program, self.values, self.horizon, self.stop)
            return state, stopped.values, stopped.steps, stopped.first_zero
        state = literal_hierarchy(program, self.values, self.horizon)[0]
        stopped, elapsed, first, _ = literal_hierarchy(program, self.values, self.horizon, self.stop)
        return state, stopped, elapsed, first

    def wire(self, mode, memory, repeats, oracle):
        return f'{mode} {int(memory)} {repeats} {self.payload(oracle)}'

    def payload(self, oracle):
        state, stopped, _, first = oracle
        first = '-' if first is None else first
        depth = '-' if self.depth is None else self.depth
        return ' '.join(map(str, (self.pid, self.horizon,
                                 len(self.values), self.stop, first, depth, '-', '-', '-',
                                 *self.values, *state, *stopped)))


def directed():
    for group, raw, values, observed in (
        ('nested', NESTED_GUARD, (5, 9, 0, 2, 0, 0), 1),
        ('independent', INDEPENDENT, (4, 11, 0, 3, 0, 1, 0, 0), 0),
        ('flat-d0', (((0,), (2,), (1,)), ((3,), (2,), (4,))),
         (3, 5, 1, 1 << 65, 0), 0),
        ('flat-delta', (((0, 1), (), (2,)), ((2,), (), (0,))),
         (9, 22, 0), 1),
    ):
        pid, _, values, names = fixture(raw, values)
        depth = 0 if group.startswith('flat') else None
        if depth == 0:
            pid = translate(pid, target=Limits(max_depth=0))
        for horizon in (0, 1, 16, 64):
            yield Case(group, pid, values, horizon, names.index(observed), depth)


def census(path, per_group):
    groups = {}
    for row in loads(path.read_bytes())['rows']:
        group = row['control']
        if group == 'one_recurrent_scc_or_acyclic' and row['classification'] == 'four_policy_branched':
            group += '/one-policy-scc' if row['history'][11] == 1 else '/many-policy-scc'
        groups.setdefault(group, []).append(row)
    rng = Random(422235)
    for group, rows in sorted(groups.items()):
        for i, row in enumerate(rng.sample(rows, min(len(rows), per_group))):
            pid = int(row['pid'])
            program = decode(pid, limits=Limits(max_depth=0))
            width = 1 + max(v for instruction in program for role in instruction for v in role)
            readers = sorted({v for sources, _, _ in program for v in sources})
            stop = readers[i % len(readers)]
            horizon = (1, 4, 17, 65, 128, 257)[i % 6]
            for bits in (4, 16, 65, 128):
                values = tuple(rng.getrandbits(bits) if rng.randrange(3) else 0 for _ in range(width))
                yield Case(group, pid, values, horizon, stop, 0)


def fixture_cases(path):
    rows = loads(path.read_bytes())
    if isinstance(rows, list):
        for row in rows:
            yield Case(**(row | {'pid': int(row['pid']), 'values': tuple(map(int, row['values']))})), None
        return
    for root in rows['cases']:
        pid = int(root['pid'])
        program = decode(pid, limits=Limits(max_depth=0))
        assert program == tuple(tuple(tuple(role) for role in row) for row in root['rows'])
        for row in root['requests']:
            case = Case(f"STOP/{root['kind']}/{root['group']}", pid,
                        tuple(map(int, row['values'])), row['horizon'], root['stop'], 0)
            expected = tuple(row['state']), tuple(row['stopped']), row['steps'], row['first']
            yield case, expected


def timed(operation):
    start = perf_counter_ns()
    result = operation()
    return result, perf_counter_ns() - start


def check(mode, answer, oracle, horizon):
    state, stopped, elapsed, first = oracle
    if mode == 's':
        assert answer == state, (answer, state)
        return 0
    if mode == 'c':
        assert (answer.values, answer.steps, answer.terminated) == (stopped, elapsed, first is not None)
        if first is not None:
            assert answer.first_zero == first
        elif answer.first_zero is not None:
            assert answer.first_zero > horizon
        return int(answer.first_zero is not None)
    status = normalize_status(answer.status)
    if status == 'FOUND':
        assert first is not None and answer.steps == first, (answer, first)
        return 1
    assert first is None and status in ('UP_TO', 'NEVER'), (answer, first)
    if status == 'UP_TO':
        assert answer.steps == horizon, (answer, horizon)
        return 0
    return 2


def python_sample(case, oracle, mode, memory, repeats):
    if memory:
        tracemalloc.start()
    try:
        pool = Pool()
        build = lambda: pool.analyze(case.pid, limits=Limits(max_depth=case.depth))
        plan, cook = (build(), 0) if memory else timed(build)
        assert plan.width == len(case.values), (plan.width, len(case.values))
        def evaluate():
            if mode == 's':
                return plan.apply(case.values, case.horizon)
            if mode == 'c':
                return plan.evaluate(case.values, case.horizon, stop_variable=case.stop)
            return plan.first_zero_until(case.values, case.horizon, case.stop)
        if memory:
            before, _ = tracemalloc.get_traced_memory()
            status = check(mode, evaluate(), oracle, case.horizon)
            after_first, _ = tracemalloc.get_traced_memory()
            for _ in range(repeats):
                check(mode, evaluate(), oracle, case.horizon)
            retained, peak = tracemalloc.get_traced_memory()
            return (0, 0, 0, status, before, after_first, retained, peak)
        first, first_ns = timed(evaluate)
        status = check(mode, first, oracle, case.horizon)
        del first
        hot = 0
        for _ in range(repeats):
            answer, duration = timed(evaluate)
            hot += duration
            check(mode, answer, oracle, case.horizon)
            del answer
        return (cook, first_ns, hot, status, 0, 0, 0, 0)
    finally:
        if memory:
            tracemalloc.stop()


def native_samples(driver, jobs, memory, repeats):
    inputs = '\n'.join(case.wire(mode, memory, repeats, oracle) for _, case, oracle, mode in jobs)
    process = run((str(driver),), input=inputs+'\n', capture_output=True, text=True,
                  encoding='ascii', timeout=180, check=True)
    samples = [tuple(map(int, line.split()))+(0,) for line in process.stdout.splitlines()]
    if process.stderr or len(samples) != len(jobs):
        raise RuntimeError((driver, process.stderr, len(samples), len(jobs)))
    return samples


def summarize(samples):
    groups = {}
    for row in samples:
        if row['memory']:
            continue
        key = row['implementation'], row['group'], row['mode']
        groups.setdefault(key, []).append(row)
    result = {}
    for key, rows in groups.items():
        result['/'.join(key)] = {
            name: [median(xs), sorted(xs)[ceil(.95*len(xs))-1]]
            for name in ('cook_ns', 'first_ns', 'hot_ns')
            for xs in ([r[name] for r in rows],)
        }
    return result


def certificates(samples, first_driver):
    dates = [(row['index'], row['implementation'], row['status']) for row in samples
             if row['mode'] == 'd' and not row['memory']]
    baseline = {i for i, implementation, status in dates
                if implementation == first_driver and status == 2}
    by_driver = {}
    for index, implementation, status in dates:
        if not implementation.startswith('Python'):
            found = by_driver.setdefault(implementation, set())
            if status == 2:
                found.add(index)
    return {name: dict(never=len(found), lost=sorted(baseline-found), added=sorted(found-baseline))
            for name, found in by_driver.items()}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--driver', type=Path, action='append', default=[])
    parser.add_argument('--only', choices=('python', 'native', 'both'), default='both')
    parser.add_argument('--census', type=Path, help='frozen residual-partition.json')
    parser.add_argument('--fixtures', type=Path, action='append', default=[],
                        help='public Case records or a shared STOP corpus')
    parser.add_argument('--modes', choices=('s', 'c', 'd'), nargs='+', default=('s', 'c', 'd'))
    parser.add_argument('--per-group', type=int, default=6)
    parser.add_argument('--rounds', type=int, default=5)
    parser.add_argument('--repeats', type=int, default=64)
    parser.add_argument('--memory', action='store_true', help='add an untimed memory round')
    parser.add_argument('--preserve-never', action='store_true',
                        help='require candidates to keep the first native driver’s NEVER proofs')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.only != 'python' and not args.driver:
        parser.error('specify --driver or --only python')
    if args.per_group < 1 or args.rounds < 1 or args.repeats < 1:
        parser.error('rounds, repeats and per-group must be positive')
    cases = list(directed())
    if args.census:
        cases.extend(census(args.census, args.per_group))
    reference = [case.oracle() for case in cases]
    for path in args.fixtures:
        for case, frozen in fixture_cases(path):
            expected = case.oracle()
            if frozen is not None:
                assert frozen == expected, (path, case, frozen, expected)
            cases.append(case)
            reference.append(expected)
    jobs = [(i, case, expected, mode)
            for i, (case, expected) in enumerate(zip(cases, reference, strict=True))
            for mode in args.modes]
    implementations = []
    if args.only != 'native':
        implementations.append(('Python', None))
    if args.only != 'python':
        drivers = [path.resolve(strict=True) for path in args.driver]
        implementations.extend((f'{i}:{path.name}', path) for i, path in enumerate(drivers))
    samples = []
    rng = Random(214603)
    # Initial imports and interpreter caches are outside the reported timing.
    if args.only != 'native':
        for _, case, oracle, mode in jobs[:12]:
            python_sample(case, oracle, mode, False, 1)
    for round_ in range(args.rounds+args.memory):
        memory = round_ == args.rounds
        repeats = 1 if memory else args.repeats
        order = rng.sample(jobs, len(jobs))
        for name, driver in rng.sample(implementations, len(implementations)):
            measurements = (native_samples(driver, order, memory, repeats) if driver else
                            (python_sample(case, oracle, mode, memory, repeats)
                             for _, case, oracle, mode in order))
            for (index, case, _, mode), values in zip(order, measurements, strict=True):
                cook, first, hot, status, before, after, retained, peak = values
                samples.append(dict(round=round_, implementation=name, index=index, mode=mode,
                                    group=case.group, memory=memory, cook_ns=cook,
                                    first_ns=first, hot_ns=hot/repeats, status=status,
                                    after_cook_bytes=before, after_first_bytes=after,
                                    retained_bytes=retained, peak_traced_bytes=peak or None))
    binaries = {name: sha256(driver.read_bytes()).hexdigest() for name, driver in implementations if driver}
    proofs = certificates(samples, next(iter(binaries), None))
    args.output.write_text(dumps(dict(cases=[asdict(case) for case in cases], binaries=binaries,
                                      summary=summarize(samples), certificates=proofs, samples=samples),
                                 indent=2)+'\n',
                           encoding='utf-8')
    if args.preserve_never and any(result['lost'] for result in proofs.values()):
        raise SystemExit(f'NEVER proofs lost: {proofs}')
    print(f'{len(cases)} cases, {len(samples)} samples, all literal checks passed')


if __name__ == '__main__':
    main()
