"""Ordered public solver queries with separately timed SQLite reopen."""
from native_test_paths import ensure_test_paths
ensure_test_paths()

from argparse import ArgumentParser
from collections import Counter
from dataclasses import asdict, dataclass
from hashlib import sha256
from json import dumps, loads
from math import ceil
from pathlib import Path
from random import Random
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory

from benchmark_public import Case, check, directed, timed
from d0 import Pool
from pid import Call, Limits, decode, encode
from test_hierarchy import fixture
from test_l0_total_regression import cases as literal_cases


_L0 = Limits(max_depth=0)
_STATUSES = ('UP_TO', 'FOUND', 'NEVER')
_MIXED = {'s': 'mixed-state', 'c': 'mixed-combined', 'd': 'mixed-stop'}


@dataclass(frozen=True)
class Sequence:
    group: str
    requests: tuple

    def describe(self):
        return dict(group=self.group, requests=[asdict(case) | {'values': list(case.values)}
                                               for case, _ in self.requests])


def collect(cases, maximum=None):
    """Keep requests in their input order within each PID and namespace."""
    groups = {}
    for case, frozen in cases:
        if maximum is not None and case.horizon > maximum:
            continue
        key = case.group, case.pid, case.depth, case.stop
        oracle = case.oracle()
        if frozen is not None and oracle != frozen:
            raise AssertionError((case, oracle, frozen))
        groups.setdefault(key, []).append((case, oracle))
    return [Sequence(group, tuple(requests)) for (group, _, _, _), requests in groups.items()]


def builtins():
    roots = tuple(directed())
    for at in range(0, len(roots), 4):
        group = roots[at:at+4]
        yield from ((case, None) for case in (*group[::-1], group[-1]))
    depth = 128
    for projected in (False, True):
        compiled, initial, labels = guarded_chain(depth, projected)
        group = 'deep/projected-guard' if projected else 'deep/shared-guard'
        for at, horizon in enumerate((64, 0, 1, 17, 3, 65, 129, 1, 64)):
            values = list(initial)
            if at in (2, 3, 5, 6):
                values[depth if at in (2, 5) else depth//2] = 0
            if at in (3, 4, 7):
                values[depth+1] = (1 << 96)+at
            yield Case(group, compiled, tuple(values[v] for v in labels),
                       horizon, labels.index(depth+1)), None
    horizons = (257, 64, 129, 1, 2048, 65, 16384, 256, 257)
    for example in literal_cases():
        pid, names = encode(example.rows, limits=_L0, index_to_name=True)
        values = tuple(example.values[v] for v in names)
        reader = example.stop if example.stop is not None else example.rows[0][0][0]
        stop = names.index(reader)
        for i, horizon in enumerate(horizons):
            # One long, fully literal request per reader. Growth fixtures
            # keep their original short horizon to bound the oracle output.
            if 'uint64' in example.name or example.name == 'ordinary_fibonacci_body':
                horizon = min(horizon, example.horizon)
            if horizon == 16384 and example.name not in ('clear_then_refill', 'two_delta_interaction',
                                                         'guard_changes_later', 'tied_minimum'):
                horizon = 2048
            entry = values if i in (0, 6, 8) else tuple(value*(1+i%3) for value in values)
            yield Case(example.name, pid, entry, horizon, stop, 0), None
    rng = Random(98254)
    for _ in range(24):
        rows = []
        for pc in range(rng.randrange(4, 9)):
            sizes = rng.choice((1, 2)) if pc else 2, rng.randrange(3), rng.randrange(3)
            variables = rng.sample(range(9), sum(sizes))
            s, g, t = sizes
            rows.append((tuple(variables[:s]), tuple(variables[s:s+g]), tuple(variables[s+g:s+g+t])))
        pid, names = encode(rows, limits=_L0, index_to_name=True)
        stop = names.index(rows[0][0][0])
        for i, horizon in enumerate((64, 0, 17, 65, 128, 257, 2048, 2, 64)):
            width = (4, 64, 97)[i%3]
            entry = tuple(rng.getrandbits(width) if rng.randrange(3) else 0 for _ in names)
            yield Case('seeded/conditional-delta', pid, entry, horizon, stop, 0), None


def guarded_chain(depth, projected):
    guard, source, target, outer = range(depth, depth+4)
    body = (((source,), (guard,), (target,)),)
    entry = (1,)*depth+(1, 13, 3, 0)
    for timer in reversed(range(depth)):
        targets = (outer,) if timer == 0 else ()
        body = (Call(((timer,), (guard,), targets), body),)
    if projected:
        # Independent sibling shares the guard, changing the root embedding.
        timer, source, target = range(depth+4, depth+7)
        body = (Call(((timer,), (guard,), ()), (((source,), (guard,), (target,)),)), *body)
        entry += (1, 7, 0)
    pid, _, _, labels = fixture(body, entry)
    return pid, entry, labels


def fixture_cases(path):
    data = loads(path.read_bytes())
    if isinstance(data, list):
        for row in data:
            yield Case(**(row | {'pid': int(row['pid']), 'values': tuple(map(int, row['values']))})), None
        return
    for root in data['cases']:
        pid, stop = int(root['pid']), root['stop']
        rows = tuple(tuple(tuple(role) for role in row) for row in root['rows'])
        if decode(pid, limits=_L0) != rows:
            raise ValueError(f'fixture uses different rows for PID {pid}')
        for query in root['requests']:
            case = Case(f"STOP/{root['kind']}/{root.get('group', 'adaptive')}", pid,
                        tuple(map(int, query['values'])), query['horizon'], stop, 0)
            expected = None
            if 'state' in query and 'stopped' in query:
                expected = tuple(query['state']), tuple(query['stopped']), query['steps'], query['first']
            yield case, expected


def python_phase(path, jobs, restore):
    case = jobs[0][1]
    root = case.pid, Limits(max_depth=case.depth)
    pool = Pool()
    def setup():
        if restore:
            pool.load(path, programs=[root], learned=True)
            if pool.stats()['analyses'] != 1:
                raise AssertionError(f'missing saved adaptive root {case.pid}')
        return pool.analyze(*root)
    plan, startup = timed(setup)
    samples = []
    for mode, case, oracle in jobs:
        if plan.width != len(case.values):
            raise AssertionError((case.pid, plan.width, len(case.values)))
        if mode == 's':
            result, ns = timed(lambda: plan.apply(case.values, case.horizon))
        elif mode == 'c':
            result, ns = timed(lambda: plan.evaluate(case.values, case.horizon, stop_variable=case.stop))
        else:
            result, ns = timed(lambda: plan.first_zero_until(case.values, case.horizon, case.stop))
        samples.append((check(mode, result, oracle, case.horizon), ns))
    save = 0 if restore else timed(lambda: pool.save(path))[1]
    return startup, save, samples


def native_phases(driver, batches, restore):
    blocks = []
    phase = 'r' if restore else 'w'
    for path, jobs in batches:
        # Forward slashes avoid quoted-string escape interpretation.
        filename = path.as_posix().replace('"', '\\"')
        lines = [f'a 0 {len(jobs)} {phase} "{filename}"']
        lines.extend(f'{mode} {case.payload(oracle)}' for mode, case, oracle in jobs)
        blocks.extend(lines)
    proc = run((str(driver),), input='\n'.join(blocks)+'\n', capture_output=True, text=True,
               encoding='utf-8', timeout=300)
    lines = proc.stdout.splitlines()
    if proc.returncode or proc.stderr or len(lines) != len(batches):
        raise RuntimeError((driver, proc.returncode, proc.stderr, len(lines), len(batches)))
    result = []
    for line, (_, jobs) in zip(lines, batches, strict=True):
        startup, save, *samples = map(int, line.split())
        if len(samples) != 2*len(jobs):
            raise RuntimeError((driver, len(samples), len(jobs)))
        if any(not 0 <= status < len(_STATUSES) for status in samples[::2]):
            raise RuntimeError(f'{driver} returned an invalid adaptive status')
        result.append((startup, save, list(zip(samples[::2], samples[1::2]))))
    return result


def schedule(requests, restore):
    if restore:
        return (('restore-stop', 'd', 0), ('restored-state', 's', requests-1),
                ('restored-combined', 'c', requests-1))
    mixed = (('scd'[(j-1)%3], j) for j in range(1, requests))
    return (('cold-stop', 'd', 0), *((_MIXED[mode], mode, j) for mode, j in mixed),
            ('hot-stop', 'd', 0))


def exercise(sequences, implementations, directions, rounds, work):
    # Rotate implementations and workloads between rounds without changing
    # the original sequence within a resident root.
    rng = Random(84721)
    samples = []
    for round_ in range(rounds):
        order = rng.sample(range(len(sequences)), len(sequences))
        for pair in rng.sample(directions, len(directions)):
            with TemporaryDirectory(dir=work, prefix='adaptive-') as folder:
                for restore, name in zip((False, True), pair, strict=True):
                    batches, labels = [], []
                    for i in order:
                        requests = sequences[i].requests
                        tagged = schedule(len(requests), restore)
                        labels.append(tagged)
                        batches.append((Path(folder)/f'{i}.sqlite',
                                        [(mode, *requests[j]) for _, mode, j in tagged]))
                    driver = implementations[name]
                    observations = (native_phases(driver, batches, restore) if driver else
                                    [python_phase(path, queries, restore) for path, queries in batches])
                    for i, tagged, (startup, save, query_samples) in zip(order, labels, observations,
                                                                        strict=True):
                        series = [(label, mode, j, status, ns) for (label, mode, j), (status, ns)
                                  in zip(tagged, query_samples, strict=True)]
                        samples.append(dict(sequence=i, round=round_, pair=pair, implementation=name,
                                            phase='reopen' if restore else 'resident', startup_ns=startup,
                                            save_ns=save, queries=series))
    return samples


def summarize(samples):
    groups = {}
    dates = {}
    facts = {}
    for row in samples:
        pair = '->'.join(row['pair'])
        phase = row['phase']
        startup = 'load' if phase == 'reopen' else 'cook'
        groups.setdefault((pair, startup), []).append(row['startup_ns'])
        if phase == 'resident':
            groups.setdefault((pair, 'save'), []).append(row['save_ns'])
        for tag, mode, request, status, ns in row['queries']:
            groups.setdefault((pair, tag), []).append(ns)
            if mode == 'd':
                key = (pair, phase, row['sequence'], row['round'], tag, request)
                dates[key] = status
                facts.setdefault((pair, phase, row['sequence']), Counter())[_STATUSES[status]] += 1
    def quantiles(values):
        ordered = sorted(values)
        return dict(count=len(values), median=median(ordered),
                    p95=ordered[ceil(.95*len(values))-1], p99=ordered[ceil(.99*len(values))-1])
    return ({'/'.join(group): quantiles(ns) for group, ns in groups.items()}, dates,
            {'/'.join(map(str, group)): counts for group, counts in facts.items()})


def compare(before, after):
    if before.keys() != after.keys():
        raise ValueError('adaptive baseline has different date requests')
    groups, lost = {}, []
    for key, prior in before.items():
        following = after[key]
        pair, phase, sequence, _, _, _ = key
        tag = f'{_STATUSES[prior]}->{_STATUSES[following]}'
        groups.setdefault((pair, phase, sequence), Counter())[tag] += 1
        if prior == 2 and following != 2:
            lost.append(key)
    return {'/'.join(map(str, group)): counts for group, counts in groups.items()}, lost


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--driver', type=Path, help='current native public benchmark executable')
    parser.add_argument('--fixtures', type=Path, action='append', default=[])
    parser.add_argument('--fixture-max-horizon', type=int, default=2048,
                        help='maximum full literal horizon in extra fixture files')
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--preserve-never', action='store_true')
    parser.add_argument('--work-dir', type=Path, default=Path(__file__).resolve().parent/'build')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.rounds < 1 or args.fixture_max_horizon < 0:
        parser.error('rounds must be positive and fixture horizon nonnegative')
    if args.preserve_never and not args.baseline:
        parser.error('--preserve-never requires --baseline')
    implementations = {'python': None}
    if args.driver:
        implementations['gmp'] = args.driver.resolve(strict=True)
    directions = [(writer, reader) for writer in implementations for reader in implementations]
    sequences = collect(builtins())
    for path in args.fixtures:
        sequences.extend(collect(fixture_cases(path), args.fixture_max_horizon))
    # Warm imported paths without touching any measured engine or database.
    args.work_dir.mkdir(parents=True, exist_ok=True)
    exercise(sequences[:1], implementations, directions, 1, args.work_dir)
    samples = exercise(sequences, implementations, directions, args.rounds, args.work_dir)
    summary, dates, facts = summarize(samples)
    fixtures = [sequence.describe() for sequence in sequences]
    report = dict(sequences=fixtures, rounds=args.rounds, summary=summary, samples=samples, facts=facts,
                  dates=[(*key, status) for key, status in sorted(dates.items())],
                  native_sha256=None if not args.driver else
                  sha256(implementations['gmp'].read_bytes()).hexdigest())
    lost = []
    if args.baseline:
        baseline = loads(args.baseline.read_bytes())
        if baseline['sequences'] != fixtures:
            raise ValueError('adaptive baseline uses different sequences')
        previous = {tuple(row[:-1]): row[-1] for row in baseline['dates']}
        report['transitions'], lost = compare(previous, dates)
        report['lost_never'] = lost
    args.output.write_text(dumps(report, indent=2)+'\n', encoding='utf-8')
    print(f'{len(sequences)} sequences, {len(dates)} dated observations, literal checks passed')
    if args.preserve_never and lost:
        raise SystemExit(f'NEVER proofs lost: {lost}')


if __name__ == '__main__':
    main()
