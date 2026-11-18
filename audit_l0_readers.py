"""Measure L0 reader admission by WordID against the frozen residual census."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
from random import Random
import sqlite3

from run_census_l0_u64_next import METRICS, digest, identity, native_chunk, python_chunk, save, tsv


def residual(build):
    previous = build / 'census64_next_batch'
    database = previous / 'results.sqlite3'
    with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)) as sql:
        weights = dict(sql.execute('SELECT word_id,pid_weight FROM admissions WHERE stage=0'))
    records = {record[0]: record for record in json.loads((previous / 'inputs.json').read_bytes())['records']
               if record[0] in weights}
    if (len(records) != 25073 or sum(weights.values()) != 25081 or records.keys() != weights.keys()
            or any(record[2] != weights[word] for word, record in records.items())):
        raise ValueError('residual census does not match the frozen WordID weights')
    return records, digest(database)


def cohorts(build, route):
    if route == 1:
        folder = build / 'study_final25_composed'
        direct = {int(row['word_id']): ('direct', 3, 0) for row in tsv(folder / 'late.tsv')
                  if row['prior'] == 'S' and row['result'] == 'admitted'}
        history = {int(row['word_id']): (row['result'], 4, 3) for row in tsv(folder / 'composed.tsv')
                   if row['result'] in ('geometric', 'algebra', 'mixed')}
        if direct.keys() & history.keys():
            raise ValueError('overlapping route 1 cohorts')
        return direct | history
    folder = build / 'study_tail64_final_readers'
    if route == 4:
        return {int(row['word_id']): (row['affine_geometric'], 5, 0)
                for row in tsv(folder / 'unit_per_word.tsv') if row['affine_geometric'] in ('early', 'terminal')}
    selected = {}
    for path in sorted(folder.glob('shard_*.json')):
        for row in json.loads(path.read_bytes())['records']:
            cycles = row.get('unresolved', ())
            factors = {len(factor)-1 for cycle in cycles if cycle['kind'].startswith('one-real-dom-')
                       for factor, multiplicity in cycle['factors'] if multiplicity == 1 and len(factor) in (4, 5)}
            if not factors:
                continue
            if row['wid'] in selected:
                raise ValueError('overlapping dominant reader cohorts')
            group = ('quartic' if 4 in factors else
                     'mixed-affine' if any(cycle['kind'].startswith('unit-drift-') for cycle in cycles)
                     else 'dominant' if row['status'] == 'single-dominant' else 'other')
            selected[row['wid']] = group, 6, row['depth']
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('study_build', type=Path, help='read-only build directory of the frozen study')
    parser.add_argument('native', type=Path, help='GMP test_l0_generic_native executable')
    parser.add_argument('output', type=Path)
    parser.add_argument('--route', type=int, choices=(0, 1, 4, 5), required=True,
                        help='0 scans the whole residue with automatic admission')
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--sample', type=int, help='sample per class, with literal and cross-runtime checks')
    parser.add_argument('--repeats', type=int, default=0, help='warm repetitions for the sampled inputs')
    parser.add_argument('--checks', action='store_true', help='check literal states and dates for every chosen WordID')
    parser.add_argument('--python-source', type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument('--after', type=Path, action='append', default=[],
                        help='exclude common admissions from an earlier measurement of this census')
    args = parser.parse_args()
    if args.workers < 1 or args.sample is not None and args.sample < 1 or args.repeats < 0:
        parser.error('invalid worker, sample or repeat count')
    records, source_digest = residual(args.study_build)
    earlier = set()
    for path in args.after:
        report = json.loads(path.read_bytes())
        if report['baseline_sha256'] != source_digest:
            raise ValueError('earlier report has a different baseline census')
        earlier.update(py[0] for _, _, py, gmp in report['records'] if py[2] and gmp[2])
    groups = {}
    labels = (cohorts(args.study_build, args.route) if args.route else
              {word: (record[6], 0, 0) for word, record in records.items()})
    for word, key in sorted(labels.items()):
        groups.setdefault(key, []).append(records[word])
    if args.sample:
        rng = Random(260025)
        groups = {key: sorted(rng.sample(group, min(args.sample, len(group)))) for key, group in groups.items()}
    work = args.python_source.resolve()
    native = args.native.resolve()
    python_digest = identity('python', work)
    chunks = [(label, stage, depth, group[i:i+24]) for (label, stage, depth), group in groups.items()
              for i in range(0, len(group), 24)]
    checks = args.checks or args.sample is not None
    runtimes = {}
    with ProcessPoolExecutor(args.workers) as python, ThreadPoolExecutor(args.workers) as gmp:
        pending = [(label, batch, python.submit(python_chunk, (work, batch, stage, depth, checks, args.repeats)),
                    gmp.submit(native_chunk, (native, batch, stage, depth, checks, args.repeats)))
                   for label, stage, depth, batch in chunks]
        for index, (label, batch, p, g) in enumerate(pending, 1):
            for record, py, cpp in zip(batch, p.result(), g.result(), strict=True):
                word = record[0]
                if word in runtimes or py[0] != word or cpp[0] != word:
                    raise ValueError(f'wrong or duplicate result for WordID {word}')
                if checks and py[2] and cpp[2] and py[9:13] + py[16:17] != cpp[9:13] + cpp[16:17]:
                    raise ValueError(f'literal or STOP comparison differs for WordID {word}')
                runtimes[word] = [label, record[2], py, cpp]
            if index % 32 == 0:
                print(f'{len(runtimes):,} WordID checked out of {sum(map(len, groups.values())):,}', flush=True)
    if identity('python', work) != python_digest:
        raise ValueError('Python sources changed during the measurement')
    counts = Counter()
    for label, weight, py, cpp in runtimes.values():
        counts[label, 'both' if py[2] and cpp[2] else 'python' if py[2] else 'gmp' if cpp[2] else 'declined'] += weight
    common = {word for word, (_, _, py, cpp) in runtimes.items() if py[2] and cpp[2]}
    projected_common = set()
    if args.route:
        name = {1: 'known_clocks_after_history', 4: 'affine_geometric', 5: 'irreducible_dominant'}[args.route]
        projected = json.loads((args.study_build / 'study_residual25081/disjoint.json').read_bytes())
        projected_common = common.intersection(projected['groups'][name]['word_ids'])

    def weight(words):
        return sum(records[word][2] for word in words)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    save(args.output, dict(route=args.route, baseline_sha256=source_digest, native_sha256=digest(native),
                           python_sources=python_digest,
                           weights=[[label, status, weight] for (label, status), weight in sorted(counts.items())],
                           common_words=len(common), common_pids=weight(common),
                           after_earlier_words=len(common-earlier), after_earlier_pids=weight(common-earlier),
                           in_frozen_partition_pids=weight(projected_common),
                           metrics=METRICS, records=[runtimes[word] for word in sorted(runtimes)]))
    print(json.dumps([[label, status, weight] for (label, status), weight in sorted(counts.items())]))


if __name__ == '__main__':
    main()
