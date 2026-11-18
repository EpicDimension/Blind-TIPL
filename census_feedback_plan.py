"""Production-classifier delta over the saved 33,554,431-PID baseline.

The baseline database is opened read-only. Only its old partial/pending PIDs
are decoded again; new maps are separate compact files under build/.
"""
from native_test_paths import INFORMATION, ensure_test_paths, project_file
ensure_test_paths()
import argparse
from collections import Counter
from datetime import datetime, timezone
import gc
import hashlib
import json
import os
from pathlib import Path
import random
import sqlite3
from time import perf_counter

from d0 import Pool
from pid import Limits, decode

HERE = Path(__file__).resolve().parent
L0 = Limits(max_depth=0)
SOURCES = ('d0.py', 'components.py', 'extensions.py', 'coexistence.py', 'pair_phases.py',
           'finite_returns.py', 'resources.py', 'reductions.py', 'finite_delta.py',
           'nonrenewable.py', 'pid.py')
RUNTIME_SOURCES = ('finite_returns_monomial.py', 'finite_returns_monomial.hpp',
                   'finite_returns.hpp', 'finite_returns_plan.hpp',
                   'finite_returns_recognize.hpp', 'finite_returns_detail.hpp',
                   'finite_returns_sqlite.inc', 'positive_fir.py', 'positive_fir.hpp',
                   'd0.cpp', 'd0.hpp', 'd0_activity.py', 'd0_activity.hpp',
                   'coexistence.hpp', 'pair_phases.hpp', 'pair_phases.inc',
                   'extensions_sqlite.inc', 'd0_sqlite.py', 'd0_binary.py')
RETURN_NAMES = {1: 'comparable_private_returns', 2: 'one_age_gain_delay',
                3: 'euclidean', 4: 'one_age_monotone_guards'}


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        while block := stream.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def classify_family(word):
    strategy = word._strategy
    if strategy == 'return':
        return RETURN_NAMES[word._reduction.kind]
    if strategy == 'pair':
        certificate = word._reduction
        return ('pair_lower_unary' if certificate.unary else
                'pair_finite_exceptions' if any(certificate.lower_weights) else 'pair_dominance')
    if strategy == 'prefix':
        recipe = word._reduction.recipe
        leaves = set()
        if recipe is not None:
            for part in recipe.parts:
                name = classify_family(part.word)
                if name is not None:
                    leaves.add(name)
        return 'prefix_to_'+('+'.join(sorted(leaves)) if leaves else 'old_engine')
    return None


def candidates(data, start, stop):
    table = tuple(tuple((position, value >> (2*position) & 3) for position in range(4)
                        if value >> (2*position) & 3) for value in range(256))
    for offset, value in enumerate(data):
        if value:
            for position, status in table[value]:
                pid = start+4*offset+position
                if pid < stop:
                    if status > 2:
                        raise ValueError('invalid baseline status')
                    yield pid, status


def pending_record(number, analysis):
    return dict(pid=number, width=analysis.width,
        program=decode(number, limits=L0),
        pending_components=[dict(width=part.word.width, deltas=part.word.deltas,
            program=part.word.program, local_to_global=part.local_to_global)
            for part in analysis.parts if not part.word.supported])


def run(baseline, output, batch=256, limit=None):
    baseline, output = Path(baseline).resolve(), Path(output).resolve()
    if output.parent not in (HERE, INFORMATION):
        raise ValueError('report must stay directly in the repository')
    baseline_digest = sha(baseline)
    sources = {name: sha(project_file(name)) for name in SOURCES}
    runtime_sources = {name: sha(project_file(name)) for name in RUNTIME_SOURCES}
    report = dict(format='pid-feedback-production-delta-v1',
        created_utc=datetime.now(timezone.utc).isoformat(),
        baseline=dict(path=str(baseline), sha256=baseline_digest), source_sha256=sources,
        source_scope='source_sha256 covers the Python classification path; runtime adjuncts are separate.',
        intervals=[], first_ten_pending=[], scope='Production Pool.analyze; old incomplete PIDs only.')
    begin = perf_counter()
    processed = 0
    with sqlite3.connect(baseline.as_uri()+'?mode=ro', uri=True) as db:
        intervals = db.execute('SELECT start,stop,report_json,map_sha256,map_2bit '
                               'FROM census_l0_ranges ORDER BY start').fetchall()
    for start, stop, original_report, expected_hash, data in intervals:
        assert hashlib.sha256(data).hexdigest() == expected_hash
        original = json.loads(original_report)
        updated = bytearray(data)
        gained, by_family, still = 0, Counter(), Counter()
        observed = Counter()
        local_processed, t0 = 0, perf_counter()
        pool = Pool()
        for number, status in candidates(data, start, stop):
            if limit is not None and processed >= limit:
                break
            if local_processed and local_processed % batch == 0:
                pool = Pool()
                gc.collect()
            analysis = pool.analyze(number, L0)
            if analysis.complete:
                gained += 1
                labels = sorted({name for part in analysis.parts
                                 if (name := classify_family(part.word)) is not None})
                if not labels:
                    raise AssertionError(('old pending gained without a new certificate', number))
                by_family[' & '.join(labels)] += 1
                new_status = 0
            else:
                new_status = 1 if any(part.word.supported for part in analysis.parts) else 2
                still['partial' if new_status == 1 else 'pending'] += 1
                if len(report['first_ten_pending']) < 10:
                    report['first_ten_pending'].append(pending_record(number, analysis))
            observed[(status, new_status)] += 1
            index, shift = divmod(number-start, 4)
            updated[index] = updated[index] & ~(3 << (2*shift)) | new_status << (2*shift)
            local_processed += 1
            processed += 1
            if processed % 20000 == 0:
                print('production census', processed, 'seconds', round(perf_counter()-begin, 2), flush=True)
        map_path = HERE/'build'/f'census_feedback_{start}_{stop}.2bit'
        map_path.write_bytes(updated)
        report['intervals'].append(dict(start_inclusive=start, stop_exclusive=stop,
            baseline_total=original['total'], baseline_complete=original['complete'],
            baseline_not_complete=original['not_complete'], reanalysed=local_processed,
            gained_complete=gained, gained_by_certificate=dict(sorted(by_family.items())),
            complete=original['complete']+gained,
            not_complete=original['not_complete']-gained,
            observed_remaining=dict(still), status_transitions={f'{a}->{b}': n for (a,b),n in observed.items()},
            seconds=perf_counter()-t0,
            map=dict(path=str(map_path.relative_to(HERE)), sha256=hashlib.sha256(updated).hexdigest(),
                     bytes=len(updated), baseline_sha256=expected_hash)))
        if limit is not None and processed >= limit:
            break
    report['total'] = sum(r['baseline_total'] for r in report['intervals'])
    report['reanalysed'] = processed
    report['gained_complete'] = sum(r['gained_complete'] for r in report['intervals'])
    report['complete'] = sum(r['complete'] for r in report['intervals'])
    report['not_complete'] = sum(r['not_complete'] for r in report['intervals'])
    report['seconds'] = perf_counter()-begin
    report['source_changed_during_run'] = {name: sha(project_file(name)) for name in SOURCES
                                            if sha(project_file(name)) != sources[name]}
    report['runtime_sha256_before'] = runtime_sources
    report['runtime_sha256_after'] = {name: sha(project_file(name)) for name in RUNTIME_SOURCES}
    report['runtime_changed_during_run'] = [name for name in RUNTIME_SOURCES
        if runtime_sources[name] != report['runtime_sha256_after'][name]]
    report['baseline_unchanged'] = sha(baseline) == baseline_digest
    report['partial_run'] = limit is not None
    report['status'] = 'PASS' if report['baseline_unchanged'] and not report['source_changed_during_run'] else 'SOURCE_CHANGED'
    output.write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps({key: report[key] for key in ('status','reanalysed','gained_complete','complete',
                                                 'not_complete','seconds','baseline_unchanged')}), flush=True)
    return report


def validate_native(report_path, samples=10000, batch=1000):
    """Stratify old-complete/newly-complete/pending, with a bounded worker."""
    from test_d0_sqlite import Native
    report_path = Path(report_path)
    report = json.loads(report_path.read_text())
    baseline = Path(report['baseline']['path'])
    assert sha(baseline) == report['baseline']['sha256']
    executable = Path(os.environ.get('D0_CPP_EXE', HERE/'build'/'d0.exe')).resolve()
    binary_sha = sha(executable)
    rng = random.Random(20261021167)
    requested = {}
    per_interval = max(1, samples//len(report['intervals']))
    with sqlite3.connect(baseline.as_uri()+'?mode=ro', uri=True) as db:
        for interval in report['intervals']:
            start, stop = interval['start_inclusive'], interval['stop_exclusive']
            old, = db.execute('SELECT map_2bit FROM census_l0_ranges WHERE start=? AND stop=?',
                              (start, stop)).fetchone()
            new = (HERE/interval['map']['path']).read_bytes()
            assert hashlib.sha256(new).hexdigest() == interval['map']['sha256']
            reservoirs = {'newly_complete': [], 'still_not_complete': []}
            seen = Counter()
            wanted = max(1, 3*per_interval//10)
            for pid, _ in candidates(old, start, stop):
                index, position = divmod(pid-start, 4)
                status = new[index] >> (2*position) & 3
                category = 'newly_complete' if not status else 'still_not_complete'
                seen[category] += 1
                reservoir = reservoirs[category]
                if len(reservoir) < wanted:
                    reservoir.append((pid, status))
                else:
                    at = rng.randrange(seen[category])
                    if at < wanted:
                        reservoir[at] = pid, status
            for category, values in reservoirs.items():
                for pid, status in values:
                    requested[pid] = status, category
            needed = per_interval-sum(map(len, reservoirs.values()))
            count = 0
            while count < needed:
                pid = rng.randrange(start, stop)
                index, position = divmod(pid-start, 4)
                old_status = old[index] >> (2*position) & 3
                new_status = new[index] >> (2*position) & 3
                if not old_status and pid not in requested:
                    assert not new_status
                    requested[pid] = 0, 'previously_complete'
                    count += 1
    for item in report['first_ten_pending']:
        requested[item['pid']] = 2, 'first_ten_pending'
    items = sorted(requested.items())
    failures, categories, begin = [], Counter(), perf_counter()
    for offset in range(0, len(items), batch):
        with Native() as native:
            for pid, (status, category) in items[offset:offset+batch]:
                answer = native.request(f'analyze {pid} 0 - - -')
                if answer['complete'] != (status == 0):
                    failures.append(dict(pid=pid, expected_complete=status == 0,
                                         native_complete=answer['complete'], category=category))
                categories[category] += 1
        print('native census validation', min(offset+batch, len(items)), '/', len(items), flush=True)
    observed_sha = sha(executable)
    report['native_validation'] = dict(status='PASS' if not failures and observed_sha == binary_sha else 'FAIL',
        executable=str(executable), executable_sha256_before=binary_sha,
        executable_sha256_after=observed_sha, samples=len(items), batch_size=batch,
        worker_processes=(len(items)+batch-1)//batch, categories=dict(categories),
        mismatches=failures, seconds=perf_counter()-begin,
        check='Native analyze.complete equals updated production map status == 0.',
        protocol='Only classification equality is checked; protocol latency is not a hot benchmark.')
    report_path.write_text(json.dumps(report, indent=2)+'\n')
    if failures or observed_sha != binary_sha:
        raise AssertionError(report['native_validation'])
    print('PASS native production map validation', len(items), flush=True)
    return report['native_validation']


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--baseline', default='build/census_l0.sqlite3')
    parser.add_argument('--output', default='Information/census_feedback_plan.json')
    parser.add_argument('--batch', type=int, default=256)
    parser.add_argument('--limit', type=int)
    parser.add_argument('--validate-native', action='store_true')
    parser.add_argument('--native-samples', type=int, default=10000)
    args = parser.parse_args()
    if args.validate_native:
        validate_native(HERE/args.output, args.native_samples)
    else:
        run(HERE/args.baseline, HERE/args.output, args.batch, args.limit)
