"""Recount the tail64 remainder using resumable production admission batches."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from contextlib import closing
import csv
import hashlib
import json
from pathlib import Path
from random import Random
import sqlite3
from statistics import median
import subprocess
import sys
from time import perf_counter_ns


ROOT = Path(__file__).resolve().parent
BUILD = ROOT / 'build'
BASELINE = BUILD / 'census64_four_groups_20261110'
DEFAULT_OUTPUT = BUILD / 'census64_next_batch'
POPULATION = 1 << 25
BASELINE_RESIDUE = 57_292
STAGES = ('unadmitted', 'geometric_crossings', 'invariant_faces', 'two_root_readers', 'three_policy_history')
KINDS = ('unadmitted', 'affine', 'quadratic', 'date')
METRICS = ('word', 'stage', 'kind', 'depth', 'constructor_ns', 'admission_ns', 'ledger_nodes',
           'gmp_retained_bytes', 'gmp_peak_bytes', 'state_checks', 'bounded_checks', 'global_checks',
           'late_dates', 'warm_state_ns', 'warm_date_ns', 'warm_ledger_bytes', 'dates', 'ledger_bytes')


def read(path):
    return json.loads(path.read_bytes())


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, separators=(',', ':'), ensure_ascii=False) + '\n', encoding='utf-8')
    temporary.replace(path)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def tsv(path):
    with path.open(encoding='utf-8', newline='') as stream:
        yield from csv.DictReader(stream, delimiter='\t')


def prior_projection(pending):
    geometry = BUILD / 'l0_geocross/full.tsv'
    readers = BUILD / 'study_tail64_reader_extension/full.tsv'
    faces = BUILD / 'study_next64_20261110/faces_results.json'
    history = BUILD / 'study_tail64_history3/admitted_wordids.json'
    paths = (geometry, readers, faces, history)
    if not all(path.is_file() for path in paths):
        return {}, {}

    def cohort(records):
        result = set()
        for word, weight in records:
            if word in result or pending[word][0] != weight:
                raise ValueError(f'bad projection weight for WordID {word}')
            result.add(word)
        return result

    def projected_rows(rows, accepted, weight_key):
        return ((int(row['word_id']), int(row[weight_key])) for row in rows if accepted(row))

    reader_rows = list(tsv(readers))
    groups = (
        cohort((*projected_rows(tsv(geometry), lambda row: row['tag'] in {'S', 'C', 'G'}, 'weight'),
                *projected_rows(reader_rows, lambda row: row['status'] == 'G', 'pid_weight'))),
        cohort((word, weight) for word, _, weight, _, _, _, status, _ in read(faces)['records']
               if status in {'L', 'Q', 'S'}),
        cohort(projected_rows(reader_rows, lambda row: row['status'] == 'A', 'pid_weight')),
        cohort((word, weight) for word, _, weight, kind, states, _ in read(history)
               if kind in {'L', 'Q', 'S'} and states <= 1536),
    )
    weights = [sum(pending[word][0] for word in cohort) for cohort in groups]
    if weights != [10790, 1928, 17460, 3886]:
        raise ValueError(f'unexpected projection weights {weights}')
    masks = Counter()
    for index, cohort in enumerate(groups):
        for word in cohort:
            masks[word] |= 1 << index
    return masks, {path.relative_to(ROOT).as_posix(): digest(path) for path in paths}


def extract(output, baseline):
    database = baseline / 'results_production.sqlite3'
    inputs = baseline / 'inputs.json'
    uri = database.resolve().as_uri() + '?mode=ro&immutable=1'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        pending = {wid: (weight, int(pid), reason) for wid, weight, pid, reason in db.execute(
            'SELECT word_id,pid_weight,example_pid,structural_class FROM admissions WHERE python=0 AND gmp=0')}
    counts = Counter()
    for weight, _, reason in pending.values():
        counts[reason] += weight
    if len(pending) != 57280 or counts != {'N': 24537, 'R': 21780, 'G': 9424, 'B': 1551}:
        raise ValueError(f'unexpected previous residue {counts}')
    masks, sources = prior_projection(pending)
    records = []
    for word, pid, weight, width, rows, depth, reason, _, _, deltas, domain in read(inputs)['records']:
        if word in pending:
            if pending.pop(word) != (weight, int(pid), reason):
                raise ValueError(f'baseline mismatch for WordID {word}')
            records.append((word, pid, weight, width, rows, depth, reason, deltas, domain, masks.get(word, 0)))
    if pending:
        raise ValueError(f'{len(pending)} baseline words missing from inputs')
    records.sort()
    output.mkdir(parents=True, exist_ok=True)
    save(output / 'inputs.json', dict(population=POPULATION, previous=counts, records=records,
                                    sources={database.name: digest(database), inputs.name: digest(inputs), **sources}))
    print(f'Extracted {len(records):,} words / {sum(counts.values()):,} PID', flush=True)


def fixture(word, width, entry):
    values = []
    for variable in range(width):
        n = (word % 97 + variable * 23 + entry * 31) % 97
        if not entry:
            value = 1 + n % 13
        elif entry == 1:
            value = int(bool(n % 5))
        elif entry == 2:
            value = n % 9
        elif entry == 3:
            value = 1 + n % 17 if not n % 2 else 0
        else:
            value = 1 << (65 + n % 23) if n % 3 else 0
        values.append(value)
    return tuple(values)


def literal_pass(rows, x):
    for sources, guards, targets in rows:
        if all(x[guard] != 0 for guard in guards):
            amount = min(x[source] for source in sources)
            for source in sources:
                x[source] -= amount
            for target in targets:
                x[target] += amount


def literal_trace(rows, values, horizon):
    state = list(values)
    dates = [None] * len(state)
    states = []
    for t in range(horizon + 1):
        states.append(tuple(state))
        for variable, value in enumerate(state):
            if value == 0 and dates[variable] is None:
                dates[variable] = t
        if t < horizon:
            literal_pass(rows, state)
    return states, dates


def literal_date(rows, values, horizon, stop):
    state = list(values)
    for t in range(horizon + 1):
        if not state[stop]:
            return t
        if t < horizon:
            literal_pass(rows, state)
    return None


def python_check(plan, word, rows, width, kind):
    states_tested = bounded_tested = global_tested = late = 0
    dates = []
    horizon = 257
    for entry in range(5):
        x = fixture(word, width, entry)
        states, first = literal_trace(rows, x, horizon)
        for t in (0, 1, 3, 31, horizon):
            for stop in (None, *range(width)):
                found = stop is not None and first[stop] is not None and first[stop] <= t
                step = first[stop] if found else t
                result = plan.run(x, t, stop)
                if (result.values, result.steps, result.first_zero) != (states[step], step, step if found else None):
                    raise ValueError(f'WordID {word}, fixture {entry}, STOP {stop}, T {t}: literal state mismatch')
                states_tested += 1
                if stop is not None:
                    date = plan.run_bounded(x, t, stop)
                    if (date.status == 'FOUND') != found or (found and date.steps != step):
                        raise ValueError(f'WordID {word}, fixture {entry}, STOP {stop}, T {t}: bounded date mismatch')
                    bounded_tested += 1
        if kind and entry < 4:
            for stop, expected in enumerate(first):
                date = plan.first_zero_global(x, stop)
                if date is None or date.status not in ('FOUND', 'NEVER'):
                    raise ValueError(f'WordID {word}, fixture {entry}, STOP {stop}: missing global decision')
                if expected is not None and (date.status, date.steps) != ('FOUND', expected):
                    raise ValueError(f'WordID {word}, fixture {entry}, STOP {stop}: global date mismatch')
                if expected is None and date.status == 'FOUND':
                    if not horizon < date.steps <= 100000 or literal_date(rows, x, date.steps, stop) != date.steps:
                        raise ValueError(f'WordID {word}, fixture {entry}, STOP {stop}: late date mismatch')
                    late += 1
                dates.append(str(date.steps) if date.status == 'FOUND' else '-')
                global_tested += 1
    return states_tested, bounded_tested, global_tested, late, ''.join(date+',' for date in dates)+'_'


def python_chunk(job):
    source, cases, stage, depth, checks, repeats = job
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))
    from l0_generic import GenericPlan
    from l0_words import Ledger

    output = []
    for word, _, _, width, raw_rows, *_ in cases:
        rows = tuple(tuple(tuple(role) for role in row) for row in raw_rows)
        ledger = Ledger()
        start = perf_counter_ns()
        plan = GenericPlan(rows, width, ledger=ledger)
        constructor = perf_counter_ns() - start
        start = perf_counter_ns()
        kind = plan.prepare_next(stage, depth)
        cook = perf_counter_ns() - start
        nodes, retained = ledger.nodes, ledger.bytes
        admitted_stage, admitted_depth = plan.next_stage, plan.next_depth
        state, bounded, global_dates, late, dates = python_check(plan, word, rows, width, kind) if checks else (0, 0, 0, 0, '_')
        warm_state = warm_date = warm_bytes = 0
        if repeats and rows and width:
            x = fixture(word, width, 0)
            stop = rows[0][0][0]
            result = plan.run(x, 1025)
            start = perf_counter_ns()
            for _ in range(repeats):
                result = plan.run(x, 1025)
            warm_state = perf_counter_ns() - start
            if kind:
                plan.first_zero_global(x, stop)
                start = perf_counter_ns()
                for _ in range(repeats):
                    plan.first_zero_global(x, stop)
                warm_date = perf_counter_ns() - start
            reference = list(x)
            for _ in range(1025):
                literal_pass(rows, reference)
            if result.steps != 1025 or result.values != tuple(reference):
                raise ValueError(f'WordID {word}: warmed state disagrees with literal evaluation')
            warm_bytes = ledger.bytes
        output.append([word, admitted_stage, kind, admitted_depth, constructor, cook, nodes, None, None,
                       state, bounded, global_dates, late, warm_state, warm_date, warm_bytes, dates, retained])
    return output


def native_chunk(job):
    source, cases, stage, depth, checks, repeats = job
    requests = []
    for word, _, _, width, rows, *_ in cases:
        operands = (operand for row in rows for role in row for operand in (len(role), *role))
        requests.append(' '.join(map(str, (word, width, len(rows), stage, depth, int(checks), repeats, *operands))))
    result = subprocess.run([str(source), '--next-census'], input='\n'.join(requests)+'\n',
                            capture_output=True, timeout=900, text=True)
    if result.returncode:
        raise RuntimeError(f'native status {result.returncode}: {result.stderr.strip()}')
    output = []
    for line in result.stdout.splitlines():
        values = line.split()
        output.append([int(value) if key != 'dates' else value for key, value in zip(METRICS, values, strict=True)])
    return output


def identity(runtime, source):
    if runtime == 'native':
        runtime_files = [source, *sorted(source.parent.glob('*gmp*.dll'))]
    else:
        runtime_files = sorted(p for p in source.glob('*.py') if not p.name.startswith(('test_', 'benchmark_', 'run_census_')))
    if not runtime_files:
        raise ValueError(f'no {runtime} files at {source}')
    return {path.name: digest(path) for path in runtime_files}


def selected(records, reference, sample):
    if reference is None and not sample:
        return records
    if not sample:
        raise ValueError('--reference needs a positive --sample')
    groups = defaultdict(list)
    for record in records:
        word, _, _, _, _, _, structural, _, _, predicted = record
        if reference is None:
            key = (structural, predicted)
        else:
            stage, kind, depth = reference[word][1:4]
            projected = bool(predicted & (1 << (stage-1))) if stage else bool(predicted)
            key = (stage, kind, depth, structural, projected)
        groups[key].append(record)
    rng = Random(2026111025)
    return sorted(record for group in groups.values() for record in rng.sample(group, min(sample, len(group))))


def validate_batch(cases, result, stage, checks):
    if len(cases) != len(result):
        raise ValueError(f'short batch: {len(result)} answers for {len(cases)} words')
    for record, row in zip(cases, result):
        word, _, _, width, *_ = record
        wid, rank, kind, depth = row[:4]
        if (len(row) != len(METRICS) or wid != word or rank not in range(5) or kind not in range(4)
                or bool(rank) != bool(kind) or (rank and stage and rank != stage) or depth not in range(4)):
            raise ValueError(f'invalid admission for WordID {word}: {row}')
        if any(v is not None and v < 0 for i, v in enumerate(row[4:], 4) if METRICS[i] != 'dates'):
            raise ValueError(f'invalid metrics for WordID {word}: {row}')
        expected = (25*(width+1), 25*width, 4*width if kind else 0) if checks else (0, 0, 0)
        if tuple(row[9:12]) != expected:
            raise ValueError(f'incomplete differential tests for WordID {word}: {row[9:12]} != {expected}')


def load_scan(directory, records, input_hash):
    manifest = read(directory / 'manifest.json')
    if manifest['inputs'] != input_hash:
        raise ValueError(f'input fingerprint changed for {directory}')
    by_id = {record[0]: record for record in records}
    words = manifest['words']
    batch = manifest['batch']
    result = {}
    for start in range(0, len(words), batch):
        rows = read(directory / f'{start//batch:05d}.json')
        validate_batch([by_id[word] for word in words[start:start+batch]], rows,
                       manifest['stage'], manifest['checks'])
        result.update((row[0], row) for row in rows)
    if len(words) != len(result):
        raise ValueError(f'duplicate words in {directory}')
    return result, manifest


def scan(args):
    output = args.output.resolve()
    path = output / 'inputs.json'
    records = read(path)['records']
    input_hash = digest(path)
    reference = load_scan(output / args.reference, records, input_hash)[0] if args.reference else None
    if reference is not None and len(reference) != len(records):
        raise ValueError('stratification needs a complete reference scan')
    cases = selected(records, reference, args.sample)
    if args.structural:
        cases = [record for record in cases if record[6] in args.structural]
    if args.limit:
        cases = cases[:args.limit]
    source = args.source.resolve()
    directory = output / args.label
    directory.mkdir(parents=True, exist_ok=True)
    meta = dict(inputs=input_hash, runner=digest(Path(__file__)), runtime=args.runtime, identity=identity(args.runtime, source), stage=args.stage,
                depth=args.depth, batch=args.batch, checks=args.checks, repeats=args.repeats, reference=args.reference,
                words=[record[0] for record in cases])
    manifest = directory / 'manifest.json'
    if manifest.is_file() and read(manifest) != meta:
        raise ValueError(f'resume manifest changed for {directory}; use a new label')
    save(manifest, meta)
    pending = []
    batches = (len(cases)+args.batch-1) // args.batch
    for start in range(0, len(cases), args.batch):
        group = cases[start:start+args.batch]
        target = directory / f'{start//args.batch:05d}.json'
        if target.is_file():
            validate_batch(group, read(target), args.stage, args.checks)
        else:
            pending.append((target, group))
    worker, pool = (native_chunk, ThreadPoolExecutor) if args.runtime == 'native' else (python_chunk, ProcessPoolExecutor)
    done = batches - len(pending)

    def publish(target, group, result):
        nonlocal done
        validate_batch(group, result, args.stage, args.checks)
        save(target, result)
        done += 1
        if done % 8 == 0:
            print(f'{args.label} {done}/{batches} batches', flush=True)

    options = args.stage, args.depth, args.checks, args.repeats
    # An external source must enter a fresh interpreter to keep its imports separate.
    if args.runtime == 'python' and source == ROOT and len(pending) == 1:
        target, group = pending[0]
        publish(target, group, worker((source, group, *options)))
    elif pending:
        with pool(max_workers=args.workers) as executor:
            jobs = {executor.submit(worker, (source, group, *options)): (target, group)
                    for target, group in pending}
            for job in as_completed(jobs):
                target, group = jobs[job]
                publish(target, group, job.result())
    if identity(args.runtime, source) != meta['identity']:
        raise ValueError('runtime changed during scan')
    print(f'{args.label} {done}/{batches} batches complete', flush=True)


def distribution(values):
    ordered = sorted(v for v in values if v is not None)
    if ordered:
        return {'median': median(ordered), 'p95': ordered[(len(ordered)-1)*95//100], 'max': ordered[-1]}
    return None


def metrics(scan_rows, manifest):
    by_stage = defaultdict(list)
    for row in scan_rows.values():
        by_stage[STAGES[row[1]]].append(dict(zip(METRICS, row, strict=True)))
    output = {}
    for name, rows in by_stage.items():
        collected = {k: distribution(row[k] for row in rows) for k in
                     ('constructor_ns', 'admission_ns', 'ledger_nodes', 'ledger_bytes', 'gmp_retained_bytes', 'gmp_peak_bytes')}
        if manifest['repeats']:
            collected['warm_ledger_bytes'] = distribution(row['warm_ledger_bytes'] for row in rows)
            for key in ('warm_state_ns', 'warm_date_ns'):
                collected[key] = distribution(row[key]/manifest['repeats'] for row in rows if row[key])
        collected['checks'] = {key: sum(row[key] for row in rows)
                               for key in ('state_checks', 'bounded_checks', 'global_checks', 'late_dates')}
        collected['words'] = len(rows)
        output[name] = collected
    return output


def benchmark_pair(output, labels, records, input_hash, native):
    fresh, fresh_manifest = load_scan(output / labels[0], records, input_hash)
    baseline, baseline_manifest = load_scan(output / labels[1], records, input_hash)
    repeats = fresh_manifest['repeats']
    if (fresh.keys() != baseline.keys() or not repeats or repeats != baseline_manifest['repeats']
            or fresh_manifest['checks'] or baseline_manifest['checks']
            or fresh_manifest['runtime'] != baseline_manifest['runtime']):
        raise ValueError(f'incomparable benchmark runs {labels}')
    by_stage = defaultdict(list)
    for word, row in fresh.items():
        if row[1:4] != native[word][1:4] or baseline[word][1] or not row[13] or not baseline[word][13]:
            raise ValueError(f'invalid benchmark pair {labels} for WordID {word}')
        by_stage[STAGES[row[1]]].append((row[13]/repeats, baseline[word][13]/repeats,
                                         row[14]/repeats if row[14] else None))
    return dict(runtime=fresh_manifest['runtime'], repeats=repeats, new=fresh_manifest['identity'],
                baseline=baseline_manifest['identity'], rows={stage: dict(
                    words=len(group), warm_state_ns=distribution(new for new, _, _ in group),
                    previous_state_ns=distribution(old for _, old, _ in group),
                    paired_state_speedup=distribution(old/new for new, old, _ in group),
                    warm_global_date_ns=distribution(date for _, _, date in group)) for stage, group in by_stage.items()})


def report(args):
    output = args.output.resolve()
    path = output / 'inputs.json'
    inputs = read(path)
    records = inputs['records']
    input_hash = digest(path)
    native, manifest = load_scan(output / args.native, records, input_hash)
    if len(native) != len(records) or manifest['stage'] or manifest['depth'] or manifest['runtime'] != 'native':
        raise ValueError('a complete automatic native admission scan is required to update the census')
    counts = Counter()
    kinds = defaultdict(Counter)
    remaining = Counter()
    by_deltas = Counter()
    discrepancies = Counter()
    audit = {}
    comparisons = {}
    projected = 'build/l0_geocross/full.tsv' in (name.replace('\\', '/') for name in inputs['sources'])
    for label in args.compare:
        check, profile = load_scan(output / label, records, input_hash)
        audit[label] = {'runtime': profile['runtime'], 'metrics': metrics(check, profile), 'manifest': profile}
        comparisons[label] = check
    mismatches = []
    rows = []
    for word, pid, weight, _, _, old_depth, old_class, deltas, domain, predicted in records:
        observed = native[word]
        _, stage, kind, depth = observed[:4]
        counts[STAGES[stage]] += weight
        kinds[STAGES[stage]][KINDS[kind]] += weight
        if not stage:
            remaining[old_class] += weight
            by_deltas[deltas] += weight
        projected_stage = (predicted & -predicted).bit_length()
        if projected and stage != projected_stage:
            discrepancies[f'{STAGES[projected_stage]} → {STAGES[stage]}'] += weight
        for label, check in comparisons.items():
            if word not in check:
                continue
            candidate = check[word]
            if candidate[1:4] != observed[1:4]:
                mismatches.append([label, word, pid, weight, observed[1:4], candidate[1:4]])
        differential = [(label, check[word][16]) for label, check in comparisons.items() if word in check and check[word][16] != '_']
        if differential and any(item[1] != differential[0][1] for item in differential[1:]):
            mismatches.append(['global dates', word, pid, weight, differential])
        rows.append((word, str(pid), weight, old_class, old_depth, deltas, domain, predicted, stage, kind, depth))
    benchmarks = {'+'.join(labels): benchmark_pair(output, labels, records, input_hash, native)
                  for labels in args.benchmark}
    result = dict(population=inputs['population'], baseline_residue=BASELINE_RESIDUE,
                  verified_words=len(native), admitted=BASELINE_RESIDUE-counts[STAGES[0]], remaining=counts[STAGES[0]],
                  counts=counts, kinds=kinds, remaining_by_previous_class=remaining, remaining_by_delta_count=by_deltas,
                  projection_discrepancies=discrepancies, parity_mismatches=mismatches,
                  native_metrics=metrics(native, manifest), native_manifest=manifest, audits=audit, benchmarks=benchmarks)
    save(output / 'summary.json', result)
    database = output / 'results.sqlite3'
    temporary = database.with_suffix('.tmp')
    with closing(sqlite3.connect(temporary)) as db, db:
        db.executescript('''DROP TABLE IF EXISTS admissions;
            CREATE TABLE admissions(word_id INTEGER PRIMARY KEY, example_pid TEXT NOT NULL,
            pid_weight INTEGER NOT NULL, previous_class TEXT NOT NULL, previous_depth INTEGER NOT NULL,
            deltas INTEGER NOT NULL, previous_domain INTEGER NOT NULL, projected_mask INTEGER NOT NULL,
            stage INTEGER NOT NULL, kind INTEGER NOT NULL, depth INTEGER NOT NULL);
            DROP TABLE IF EXISTS metadata;
            CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);''')
        db.executemany('INSERT INTO admissions VALUES(?,?,?,?,?,?,?,?,?,?,?)', rows)
        db.executemany('INSERT INTO metadata VALUES(?,?)', (
            ('inputs_sha256', input_hash), ('stage_names', json.dumps(STAGES)), ('kind_names', json.dumps(KINDS)),
            ('baseline_residue', str(BASELINE_RESIDUE)), ('population', str(inputs['population']))))
        if db.execute('PRAGMA quick_check').fetchone() != ('ok',):
            raise ValueError('census result did not pass quick_check')
    temporary.replace(database)
    print(json.dumps({k: result[k] for k in ('population', 'baseline_residue', 'admitted', 'remaining', 'counts', 'kinds',
                                             'remaining_by_previous_class', 'projection_discrepancies', 'parity_mismatches')}, indent=2))


def natural(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError('expected a nonnegative integer')
    return number


def positive(value):
    number = natural(value)
    if not number:
        raise argparse.ArgumentTypeError('expected a positive integer')
    return number


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    commands = p.add_subparsers(dest='command', required=True)
    source = commands.add_parser('extract')
    source.add_argument('--baseline', type=Path, default=BASELINE)
    work = commands.add_parser('scan')
    work.add_argument('runtime', choices=('native', 'python'))
    work.add_argument('source', type=Path)
    work.add_argument('label')
    work.add_argument('--stage', type=int, choices=range(5), default=0)
    work.add_argument('--depth', type=int, choices=range(4), default=0)
    work.add_argument('--batch', type=positive, default=64)
    work.add_argument('--workers', type=positive, default=4)
    work.add_argument('--limit', type=positive)
    work.add_argument('--sample', type=positive)
    work.add_argument('--reference')
    work.add_argument('--structural', choices=('N', 'R', 'G', 'B'), action='append')
    work.add_argument('--checks', action='store_true')
    work.add_argument('--repeats', type=natural, default=0)
    summary = commands.add_parser('summary')
    summary.add_argument('native')
    summary.add_argument('--compare', action='append', default=[])
    summary.add_argument('--benchmark', nargs=2, metavar=('NEW', 'BASELINE'), action='append', default=[])
    args = p.parse_args()
    if args.command == 'extract':
        extract(args.output.resolve(), args.baseline.resolve())
    elif args.command == 'scan':
        scan(args)
    else:
        report(args)


if __name__ == '__main__':
    main()
