r"""Measure production structural recipes on the residual tail64 WordIDs.

Use --study-build with the original read-only build directory. The default
output is under the current worktree's build directory.

  .\build_l0_generic.ps1 -OutputName test_l0_structure.exe
  python -B audit_l0_structure.py --study-build ../.. \
    --native build/l0_generic_native/test_l0_structure.exe --cohort all

Each WordID uses a fresh Ledger shared by all its distinct active-PC
variants. A word is fully admitted only when every variant is admitted.
Kind 3 guarantees STOP and retains the exact fallback for complete state.
For the late route, kind 1 is a conditional recipe and does not count as coverage.
"""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from hashlib import file_digest
from itertools import islice
import json
from pathlib import Path
from random import Random
import sqlite3
from statistics import median
import subprocess
import sys
from time import perf_counter_ns

from l0_generic import GenericPlan, _retained_size
from l0_words import Ledger


ROOT = Path(__file__).resolve().parent
ROUTES = ('guards', 'faces', 'history4', 'late')
PROJECTIONS = {'guards': 'combine_3.json', 'faces': 'combine_1.json'}
KINDS = {'L': 1, 'Q': 2, 'S': 3}
STATUS = {'FOUND': 0, 'UP_TO': 1, 'NEVER': 2}


@dataclass(frozen=True)
class Word:
    id: int
    pid: int
    weight: int
    width: int
    rows: tuple
    projected: str

    def wire(self):
        return [self.width, len(self.rows), *(part for row in self.rows for role in row
                                              for part in (len(role), *role))]


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    with path.open('rb') as source:
        return file_digest(source, 'sha256').hexdigest()


def cohort(study, route, projected_only):
    previous = study / 'census64_next_batch'
    database = previous / 'results.sqlite3'
    uri = database.resolve().as_uri() + '?mode=ro&immutable=1'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        weights = dict(db.execute('SELECT word_id,pid_weight FROM admissions WHERE stage=0'))
    if len(weights) != 25073 or sum(weights.values()) != 25081:
        raise ValueError('unexpected frozen residual census')
    inputs = {row[0]: row for row in read(previous / 'inputs.json')['records'] if row[0] in weights}
    if route == 'late':
        projections = ((word, weight, inputs[word][6]) for word, weight in weights.items())
    elif route == 'history4':
        history = study / 'study_tail64_history4/exhaustive'
        qualified = {word: (word, weight, kind if kind in ('L', 'Q') else 'S')
                     for word, _, weight, kind, *_ in read(history / 'qualified_wordids.json')}
        if projected_only:
            projections = qualified.values()
        else:
            projections = (qualified.get(word, (word, weights[word], status))
                           for shard in sorted(history.glob('[0-9]*.json'))
                           for word, status, *_ in read(shard))
    else:
        projections = read(study / 'study_residual25081' / PROJECTIONS[route])['records']
    seen, words = set(), []
    for word, weight, kind, *_ in projections:
        if word in seen or weights[word] != weight or inputs[word][2] != weight:
            raise ValueError(f'bad projected WordID or PID weight for {word}')
        seen.add(word)
        if projected_only and kind not in KINDS:
            continue
        _, pid, _, width, rows, *_ = inputs[word]
        program = tuple(tuple(tuple(role) for role in row) for row in rows)
        words.append(Word(word, int(pid), weight, width, program, kind))
    return sorted(words, key=lambda item: item.id)


def sample(words, limit, seed):
    if not limit or len(words) <= limit:
        return words
    rng, buckets = Random(seed), defaultdict(list)
    for word in words:
        buckets[word.projected].append(word)
    for bucket in buckets.values():
        rng.shuffle(bucket)
    selected = []
    while len(selected) < limit:
        for kind in sorted(buckets):
            if buckets[kind]:
                selected.append(buckets[kind].pop())
                if len(selected) == limit:
                    break
    return sorted(selected, key=lambda word: word.id)


def guard_variants(word):
    written = {v for sources, _, targets in word.rows for v in (*sources, *targets)}
    fixed = sorted({v for _, guards, _ in word.rows for v in guards} - written)
    if len(fixed) > 7:
        raise ValueError(f'WordID {word.id} exceeds the original seven-guard study')
    bits = {v: 1 << i for i, v in enumerate(fixed)}
    conditions = [sum(bits.get(v, 0) for v in guards) for _, guards, _ in word.rows]
    representative = {}
    for mask in reversed(range(1 << len(fixed))):
        active = tuple(pc for pc, required in enumerate(conditions) if mask & required == required)
        representative.setdefault(active, mask)
    return fixed, tuple(representative.values())


def apply_guard_mask(values, fixed, mask):
    values = list(values)
    for i, variable in enumerate(fixed):
        values[variable] = (values[variable] or 1) if mask >> i & 1 else 0
    return tuple(values)


def variants(word, route):
    if route == 'guards':
        fixed, masks = guard_variants(word)
        return tuple(apply_guard_mask((0,) * word.width, fixed, mask) for mask in masks)
    return ((),)


def grade(kinds):
    return max(kinds) if all(kinds) else 0


def route_grade(route, kinds):
    if route == 'late':
        return 3 if kinds == [3] else 0
    return grade(kinds)


def python_admission(job):
    word, route = job
    ledger = Ledger()
    start = perf_counter_ns()
    plan = GenericPlan(word.rows, word.width, ledger=ledger)
    constructor = perf_counter_ns() - start
    choices = variants(word, route)
    kinds, cooking = [], []
    for values in choices:
        start = perf_counter_ns()
        if route == 'guards':
            kind = plan.prepare_guards(values)
        elif route == 'history4':
            kind = plan.prepare_history_four()
        elif route == 'late':
            kind = plan.prepare_late()
        else:
            kind = plan.prepare_next(2) if route == 'legacy-face' else plan.prepare_composed_face()
        cooking.append(perf_counter_ns() - start)
        kinds.append(kind)
    return dict(word=word.id, kind=route_grade(route, kinds), variants=kinds, constructor_ns=constructor,
                cook_ns=sum(cooking), first_cook_ns=cooking[0],
                ledger_nodes=ledger.nodes, ledger_bytes=ledger.bytes,
                retained_bytes=_retained_size(plan))


def native_batch(job):
    executable, route, words = job
    lines = []
    for word in words:
        w = word.wire()
        if route != 'legacy-face':
            inputs = variants(word, route)
            tokens = [word.id, *w[:2], len(inputs), *w[2:], *(v for x in inputs for v in x)]
        else:
            tokens = [word.id, *w[:2], 2, 0, 0, 0, *w[2:]]
        lines.append(' '.join(map(str, tokens)))
    mode = {'guards': '--guard-census', 'faces': '--face-census', 'history4': '--history-four-census',
            'late': '--late-census', 'legacy-face': '--next-census'}[route]
    process = subprocess.run([executable, mode], input='\n'.join(lines) + '\n', text=True,
                             capture_output=True, timeout=900)
    if process.returncode:
        raise RuntimeError(f'native {route} starting at WordID {words[0].id}: {process.stderr}')
    output = process.stdout.splitlines()
    results = []
    for word, line in zip(words, output, strict=True):
        fields = line.split()
        assert int(fields[0]) == word.id, (word.id, line)
        if route != 'legacy-face':
            _, ctor, cook, nodes, used, retained, peak, *kinds = map(int, fields)
            metrics = {'retained_bytes': retained, 'gmp_peak_bytes': peak}
            n = len(variants(word, route))
            if len(kinds) == n + 1:
                metrics['first_cook_ns'] = kinds.pop(0)
            assert len(kinds) == n
        else:
            _, _, kind, _, ctor, cook, nodes, retained, peak = map(int, fields[:9])
            used = int(fields[-1])
            kinds, metrics = [kind], {'gmp_retained_bytes': retained, 'gmp_peak_bytes': peak,
                                      'first_cook_ns': cook}
        results.append(dict(word=word.id, kind=route_grade(route, kinds), variants=kinds, constructor_ns=ctor,
                            cook_ns=cook, ledger_nodes=nodes, ledger_bytes=used, **metrics))
    return results


def chunks(items, size):
    items = iter(items)
    while group := tuple(islice(items, size)):
        yield group


def admission(words, route, executable, jobs):
    def collect(items, backend):
        rows = []
        for row in items:
            rows.append(row)
            if len(rows) % 1024 == 0:
                print(f'{route} {backend} {len(rows)}/{len(words)}', file=sys.stderr, flush=True)
        return rows

    if executable:
        with ThreadPoolExecutor(jobs) as pool:
            batches = pool.map(native_batch, ((executable, route, batch) for batch in chunks(words, 64)))
            return collect((row for result in batches for row in result), 'gmp')
    if jobs == 1 or len(words) <= 1:
        return collect((python_admission((word, route)) for word in words), 'python')
    with ProcessPoolExecutor(jobs) as pool:
        return collect(pool.map(python_admission, ((word, route) for word in words), chunksize=8), 'python')


@contextmanager
def native_session(executable, word):
    with subprocess.Popen([executable, '--session'], text=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        def request(*tokens):
            process.stdin.write(' '.join(map(str, tokens)) + '\n')
            process.stdin.flush()
            line = process.stdout.readline()
            if not line:
                raise RuntimeError(f'native WordID {word.id}: {process.stderr.read()}')
            return line

        process.stdin.write(' '.join(map(str, word.wire())) + '\n')
        try:
            yield request
        except BaseException:
            if process.poll() is None:
                process.kill()
            raise
        else:
            process.stdin.write('Q\n')
            process.stdin.close()
            if process.wait(timeout=60):
                raise RuntimeError(f'native WordID {word.id}: {process.stderr.read()}')


def literal(rows, initial, horizon):
    state = list(initial)
    first = [None] * len(state)
    states = [initial]
    for step in range(horizon + 1):
        for v, value in enumerate(state):
            if value == 0 and first[v] is None:
                first[v] = step
        if step == horizon:
            break
        for sources, guards, targets in rows:
            if all(state[v] > 0 for v in guards):
                amount = min(state[v] for v in sources)
                for v in sources:
                    state[v] -= amount
                for v in targets:
                    state[v] += amount
        states.append(tuple(state))
    return states, first


def verify_word(word, route, native, repeats, baseline=None):
    ledger = Ledger()
    plan = GenericPlan(word.rows, word.width, ledger=ledger)
    checked = Counter()
    times = defaultdict(list)
    horizons = (0, 1, 2, 17, 127, 257)
    rng = Random(word.id)
    if route != 'guards':
        if route == 'legacy-face':
            py_kind = plan.prepare_next(2)
            command = ('N', 2, 0)
            recipe = plan._next
        elif route == 'history4':
            py_kind = plan.prepare_history_four()
            command = ('H',)
            recipe = None
        elif route == 'late':
            py_kind = plan.prepare_late()
            command = ('Y',)
            recipe = None
        else:
            py_kind = plan.prepare_composed_face()
            command = ('J',)
            recipe = plan._face
        if recipe:
            prefix = recipe.prefix
            horizons = tuple(sorted(set((*horizons, max(0, prefix-1), prefix, prefix+1))))
        gmp_kind = json.loads(native(*command))['kind'] if native else 0
        if route == 'late':
            py_kind, gmp_kind = route_grade(route, [py_kind]), route_grade(route, [gmp_kind])
    else:
        fixed, masks = guard_variants(word)
    for mask in (masks if route == 'guards' else (0,)):
        for huge in (False, True):
            choices = (0, 1, 3, 17, (1 << 96) + 5) if huge else (0, 1, 3, 5, 17)
            values = tuple(rng.choice(choices) for _ in range(word.width))
            if huge:
                values = ((1 << 96) + 5, *values[1:])
            if route == 'guards':
                values = apply_guard_mask(values, fixed, mask)
                py_kind = plan.prepare_guards(values)
                gmp_kind = json.loads(native('G', *values))['kind'] if native else 0
            states, first = literal(word.rows, values, horizons[-1])
            for horizon in horizons:
                for stop in (None, *range(word.width)):
                    found = stop is not None and first[stop] is not None and first[stop] <= horizon
                    step = first[stop] if found else horizon
                    state = plan.run(values, horizon, stop)
                    assert (state.values, state.steps, state.terminated) == (states[step], step, found), (
                        word.id, values, horizon, stop, state)
                    checked['python_state'] += 1
                    if native:
                        status, native_step, *out = map(int, native('R', horizon, -1 if stop is None else stop, 0, *values).split())
                        assert (tuple(out), native_step, status == 0) == (states[step], step, found), (
                            word.id, values, horizon, stop, out)
                        checked['gmp_state'] += 1
                    if stop is None:
                        continue
                    date = plan.first_zero_until(values, horizon, stop)
                    assert (date.status == 'FOUND') == found and (not found or date.steps == step)
                    checked['python_stop'] += 1
                    if native:
                        status, native_step = map(int, native('R', horizon, stop, 1, *values).split())
                        assert (status == 0) == found and (not found or native_step == step)
                        checked['gmp_stop'] += 1
            # Date-only verification on huge states would need a separate time cap
            # for nonadmitted fallbacks. The bounded checks still cover these inputs.
            if not huge and (py_kind or gmp_kind):
                repeats_state = len(set(states)) < len(states)
                for stop in range(word.width):
                    never = first[stop] is None and (repeats_state or stop not in plan.consumed)
                    python = plan.first_zero_global(values, stop) if py_kind else None
                    if py_kind:
                        assert python is not None and python.status != 'UP_TO', (word.id, values, stop, python)
                        if never:
                            assert python.status == 'NEVER'
                            checked['python_global_literal'] += 1
                        elif first[stop] is not None or python.status == 'FOUND' and python.steps <= horizons[-1]:
                            assert python.status == 'FOUND' and python.steps == first[stop]
                            checked['python_global_literal'] += 1
                        checked['python_global_stop'] += 1
                    if gmp_kind:
                        status, native_step = map(int, native('R', 0, stop, 2, *values).split())
                        assert status in (0, 2), (word.id, values, stop, status)
                        if never:
                            assert status == 2
                            checked['gmp_global_literal'] += 1
                        elif first[stop] is not None or status == 0 and native_step <= horizons[-1]:
                            assert status == 0 and native_step == first[stop]
                            checked['gmp_global_literal'] += 1
                        if python is not None:
                            assert status == STATUS[python.status] and (status != 0 or native_step == python.steps)
                        checked['gmp_global_stop'] += 1
            if repeats and not huge:
                stop = next((v for v in plan.consumed if values[v]), plan.consumed[0])
                for mode, name, operation in (
                    (0, 'state', lambda: plan.run(values, 257)),
                    (1, 'stop', lambda: plan.first_zero_until(values, 257, stop)),
                    (2, 'global_stop', lambda: plan.first_zero_global(values, stop)),
                ):
                    if mode != 2 or py_kind:
                        operation()
                        start = perf_counter_ns()
                        for _ in range(repeats):
                            operation()
                        times['python_' + name].append((perf_counter_ns()-start)/repeats)
                    target = -1 if mode == 0 else stop
                    if native and (mode != 2 or gmp_kind):
                        times['gmp_' + name].append(json.loads(native('B', repeats, 257, target, mode, *values))['ns']/repeats)
                    if baseline and mode != 2:
                        status, step, *out = map(int, baseline('R', 257, target, mode, *values).split())
                        if mode == 0:
                            assert step == 257 and tuple(out) == states[257]
                        else:
                            assert (status == 0) == (first[stop] is not None)
                            assert status != 0 or step == first[stop]
                        elapsed = json.loads(baseline('B', repeats, 257, target, mode, *values))['ns']
                        times['baseline_gmp_' + name].append(elapsed/repeats)
    return dict(word=word.id, checks=dict(checked), warm_ns={key: median(value) for key, value in times.items()},
                python_ledger_bytes=ledger.bytes, python_retained_bytes=_retained_size(plan),
                gmp_storage=json.loads(native('S')) if native else None)


def summary(words, rows, excluded):
    by_id = {word.id: word for word in words}
    admitted = {row['word'] for row in rows if row['kind']}
    weight = lambda ids: sum(by_id[i].weight for i in ids)
    counts = Counter()
    variant_counts = Counter()
    partial = 0
    for row in rows:
        counts[row['kind']] += by_id[row['word']].weight
        kinds = row.get('variants', ())
        variant_counts.update(kinds)
        if kinds and not row['kind'] and any(kinds):
            partial += by_id[row['word']].weight
    metrics = {}
    for key in ('constructor_ns', 'cook_ns', 'first_cook_ns', 'ledger_bytes', 'retained_bytes',
                'gmp_retained_bytes', 'gmp_peak_bytes'):
        values = sorted(row[key] for row in rows if row['kind'] and key in row)
        if values:
            metrics[key] = dict(p50=median(values), p95=values[(len(values)-1)*95//100], maximum=values[-1])
    return dict(words=len(words), pids=weight(by_id), admitted_words=len(admitted), admitted_pids=weight(admitted),
                additional_pids=weight(admitted-excluded), partially_admitted_pids=partial,
                by_kind=dict(counts), variants_by_kind=dict(variant_counts), metrics=metrics,
                admitted_ids=sorted(admitted))


def save(path, output):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(output, separators=(',', ':')) + '\n', encoding='utf-8')
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--study-build', type=Path, required=True)
    parser.add_argument('--native', type=Path)
    parser.add_argument('--baseline-native', type=Path, help='compare bounded warm queries with the old driver')
    parser.add_argument('--backend', choices=('python', 'gmp', 'both'), default='both')
    parser.add_argument('--route', choices=(*ROUTES, 'both', 'all'), default='both',
                        help='both selects guards and faces; all also selects history4')
    parser.add_argument('--face-baseline', action='store_true', help='measure the existing stage 2 recipe')
    parser.add_argument('--cohort', choices=('projected', 'all'), default='projected')
    parser.add_argument('--limit', type=int, default=0, help='stratified sample of each input cohort')
    parser.add_argument('--jobs', type=int, default=2)
    parser.add_argument('--check', type=int, default=0, help='admitted WordIDs to check against literal')
    parser.add_argument('--repeats', type=int, default=25)
    parser.add_argument('--exclude', type=Path, action='append', default=[],
                        help='JSON arrays of already admitted WordIDs, e.g. the preceding route')
    parser.add_argument('--only', type=Path, help='JSON array of WordIDs to measure')
    parser.add_argument('--output', type=Path, default=ROOT / 'build/l0_structure_audit/results.json')
    args = parser.parse_args()
    if args.backend != 'python' and not args.native:
        parser.error('--native is required for a GMP run')
    if min(args.limit, args.check, args.repeats) < 0 or args.jobs < 1:
        parser.error('limits must be nonnegative and jobs positive')
    if not args.output.resolve().is_relative_to(ROOT / 'build'):
        parser.error('write audit results inside the current worktree build directory')
    native = str(args.native.resolve()) if args.native else None
    baseline = str(args.baseline_native.resolve()) if args.baseline_native else None
    backend = ('python', 'gmp') if args.backend == 'both' else (args.backend,)
    excluded = {name: {int(word) for source in args.exclude for word in read(source)} for name in backend}
    only = {int(word) for word in read(args.only)} if args.only else None
    if args.route == 'late' and args.cohort != 'all':
        parser.error('the late route requires --cohort all')
    if len(backend) == 2:
        excluded['joint'] = excluded['python'].copy()
    previous = args.study_build / 'census64_next_batch'
    source_names = ('l0_generic.py', 'l0_linear.py', 'l0_classify.py', 'l0_words.py',
                    'l0_dynamic.py', 'l0_extended.py', 'l0_history_four.py', 'l0_late.py')
    output = dict(complete=False, cohort=args.cohort, limit=args.limit, jobs=args.jobs,
                  checks=args.check, warm_repeats=args.repeats,
                  frozen_sha256={name: digest(previous / name) for name in ('inputs.json', 'results.sqlite3')},
                  python_sha256={name: digest(ROOT / name) for name in source_names if (ROOT / name).is_file()},
                  native_sha256=digest(args.native) if args.native else None,
                  baseline_native_sha256=digest(args.baseline_native) if baseline else None,
                  face_baseline=args.face_baseline, routes={})
    selected_routes = ROUTES[:3] if args.route == 'all' else ROUTES[:2] if args.route == 'both' else (args.route,)
    for route in selected_routes:
        words = cohort(args.study_build, route, args.cohort == 'projected')
        if only is not None:
            words = [word for word in words if word.id in only]
            if route == 'late' and {word.id for word in words} != only:
                raise ValueError('--only contains WordIDs outside the frozen cohort')
        words = sample(words, args.limit, 385427)
        recipe = 'legacy-face' if route == 'faces' and args.face_baseline else route
        details, admissions = {}, {}
        output['routes'][route] = details
        start = perf_counter_ns()
        for name in backend:
            rows = admission(words, recipe, native if name == 'gmp' else None, args.jobs)
            report = summary(words, rows, excluded[name])
            admissions[name] = set(report['admitted_ids'])
            excluded[name].update(admissions[name])
            details[name] = dict(summary=report, records=rows)
            save(args.output, output)
            print(route, name, {key: value for key, value in report.items() if key != 'admitted_ids'}, flush=True)
        if len(backend) == 2:
            good = admissions['python'] & admissions['gmp']
            pairs = list(zip(details['python']['records'], details['gmp']['records'], strict=True))
            joint = [{'word': py['word'], 'kind': grade((py['kind'], gmp['kind']))} for py, gmp in pairs]
            details['joint'] = summary(words, joint, excluded['joint'])
            pairings = Counter((py['kind'], gmp['kind']) for py, gmp in pairs)
            details['joint']['grade_pairs'] = [(*kinds, count) for kinds, count in sorted(pairings.items())]
            excluded['joint'].update(good)
        else:
            good = admissions[backend[0]]
        details['verification'] = []
        if args.check:
            for word in sample([word for word in words if word.id in good], args.check, 864579):
                with (native_session(native, word) if native else nullcontext()) as request, (
                        native_session(baseline, word) if baseline else nullcontext()) as reference:
                    result = verify_word(word, recipe, request, args.repeats, reference)
                details['verification'].append(result)
            checks = Counter()
            for result in details['verification']:
                checks.update(result['checks'])
            details['check_totals'] = dict(checks)
            print(route, 'verification', details['check_totals'], flush=True)
        details['seconds'] = (perf_counter_ns() - start)/1e9
        save(args.output, output)
    output['complete'] = True
    save(args.output, output)


if __name__ == '__main__':
    main()
