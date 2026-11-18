"""Reproduce independent L0/tree component checks, writing only inside this folder.

The literal interpreter below executes ordinary instructions and CALL bodies.
It imports no historical engine and does not use production decomposition to
decide which outputs should be known.  Native binaries are not executed.
"""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import sqlite3
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch

import numpy as np

from components import Pending
from d0 import Pool
from d0_guarded import Flow
from native_test_paths import project_file
from pid import Call, Limits, decode, encode


HERE = Path(__file__).resolve().parents[1]
SEED = 2026101811
SOURCES = ('pid.py', 'd0.py', 'd0_guarded.py', 'd0_binary.py',
           'd0_sqlite.py', 'components.py', 'nonrenewable.py', 'validate_components.py')
HORIZONS = (0, 1, 2, 5)


def hashes():
    return {name: hashlib.sha256(project_file(name).read_bytes()).hexdigest()
            for name in SOURCES}


def rows(program):
    for node in program:
        if isinstance(node, Call):
            yield node.header
            yield from rows(node.body)
        else:
            yield node


def events(program):
    for node in program:
        if isinstance(node, Call):
            yield 1, node.header
            yield from events(node.body)
            yield 2, None
        else:
            yield 0, node


def rename(program, names):
    def row(instruction):
        return tuple(tuple(sorted(names[v] for v in role)) for role in instruction)
    return tuple(Call(row(node.header), rename(node.body, names))
                 if isinstance(node, Call) else row(node) for node in program)


def literal(program, values, steps):
    """CALL captures its timer; its guard is tested at complete body boundaries."""
    result = list(values)
    def one_pass(body):
        for node in body:
            if isinstance(node, Call):
                source, guards, targets = node.header
                budget = result[source[0]]
                completed = 0
                while completed < budget and all(result[g] > 0 for g in guards):
                    one_pass(node.body)
                    completed += 1
                result[source[0]] -= completed
                for target in targets:
                    result[target] += completed
            else:
                sources, guards, targets = node
                if all(result[g] > 0 for g in guards):
                    amount = min(result[v] for v in sources)
                    for source in sources:
                        result[source] -= amount
                    for target in targets:
                        result[target] += amount
    for _ in range(steps):
        one_pass(program)
    return tuple(result)


def layout(program, width):
    """Independent adjacency/BFS oracle: each entire root CALL is one atom."""
    all_rows = tuple(rows(program))
    written = {v for source, _, targets in all_rows for v in source+targets}
    adjacency = {v: set() for v in written}
    atoms = []
    for node in program:
        touched = {v for row in rows((node,)) for role in row for v in role}
        mutable = touched & written
        for v in mutable:
            adjacency[v].update(mutable)
        atoms.append((node, mutable))
    remaining, groups = set(written), []
    while remaining:
        pending, group = [min(remaining)], set()
        while pending:
            v = pending.pop()
            if v not in group:
                group.add(v)
                pending.extend(adjacency[v]-group)
        remaining.difference_update(group)
        body = tuple(node for node, mutable in atoms if mutable & group)
        all_body_rows = tuple(rows(body))
        parameters = {v for row in all_body_rows for role in row for v in role}-group
        calls = sum(tag == 1 for tag, _ in events(body))
        deltas = sum(tag == 0 and len(row[0]) == 2 for tag, row in events(body))
        groups.append((tuple(sorted(group)), tuple(sorted(parameters)), body,
                       'call' if calls else 'delta' if deltas else 'D0', calls, deltas))
    return tuple(groups), tuple(v for v in range(width) if v not in written)


def shape(plan, program, report):
    groups, parameters = layout(program, plan.width)
    assert tuple(plan.parameters) == parameters
    assert plan.complete == all(solvable(group[2]) for group in groups)
    assert len(plan.parts) == len(groups)
    routes = [None]*plan.width
    for index, (part, group) in enumerate(zip(plan.parts, groups)):
        owned, readonly, nodes, family, calls, deltas = group
        assert tuple(sorted(part.owned)) == owned
        assert tuple(sorted(part.parameters)) == readonly
        assert (part.family, part.word.calls, part.word.deltas) == (family, calls, deltas)
        assert set(part.local_to_global) == set(owned+readonly)
        word_events = (part.word.program if calls else tuple((0, row) for row in part.word.program))
        lifted = tuple((tag, None if row is None else
                        tuple(tuple(sorted(part.local_to_global[v] for v in role)) for role in row))
                       for tag, row in word_events)
        expected = tuple((tag, None if row is None else tuple(tuple(sorted(role)) for role in row))
                         for tag, row in events(nodes))
        assert lifted == expected
        for local in part.word.owned:
            routes[part.local_to_global[local]] = index, local
        report['components_checked'] += 1
        report['component_families'][family] += 1
    assert tuple(plan.routes) == tuple(routes)
    report['layouts_checked'] += 1
    return groups, parameters


def solvable(program):
    if any(isinstance(node, Call) for node in program):
        return False
    targets = {v for _, _, out in program for v in out}
    return all(not targets.intersection(source) for source, _, _ in program if len(source) == 2)


def oracle_first_zero(program, values, variable, variables):
    if not values[variable]:
        return 0
    resource = {v for source, _, _ in program if len(source) == 2 for v in source}
    current = tuple(value if i in resource else int(value > 0) for i, value in enumerate(values))
    seen, time = set(), 0
    while True:
        key = tuple(current[v] if v in resource else current[v] > 0 for v in variables)
        if key in seen:
            return None
        seen.add(key)
        current = tuple(value if i in resource else int(value > 0)
                        for i, value in enumerate(literal(program, current, 1)))
        time += 1
        if not current[variable]:
            return time


def checked_projection(plan, program, values, steps, groups, parameters, report):
    expected = literal(program, values, steps)
    known = (tuple(range(plan.width)) if not steps else
             tuple(sorted(set(parameters).union(*(set(group[0]) for group in groups if group[3] == 'D0')))))
    projection = plan.apply_d0(values, steps)
    assert projection.indices == known
    assert projection.values == tuple(expected[v] for v in known)
    assert (projection.width, projection.steps, projection.complete) == (plan.width, steps, len(known) == plan.width)
    assert projection.known_mask == sum(1 << v for v in known)
    solved = (tuple(range(plan.width)) if not steps else tuple(sorted(set(parameters).union(
        *(set(group[0]) for group in groups if solvable(group[2]))))))
    supported = plan.evaluate_known(values, steps)
    assert supported.indices == solved
    assert supported.values == tuple(expected[v] for v in solved)
    assert (supported.steps, supported.first_zero, supported.terminated) == (steps, None, False)
    if not steps or plan.complete:
        assert plan.apply(values, steps) == expected
        report['full_evaluations'] += 1
    else:
        try:
            plan.apply(values, steps)
        except Pending:
            report['pending_rejections'] += 1
        else:
            raise AssertionError('pending full result was fabricated')
    report['literal_evaluations'] += 1
    return projection


def random_row(rng, names, d0=False):
    names = list(names)
    rng.shuffle(names)
    ns = 1 if d0 else rng.randrange(1, 3)
    ng = rng.randrange(3)
    nt = rng.randrange(3)
    return tuple(names[:ns]), tuple(names[ns:ns+ng]), tuple(names[ns+ng:ns+ng+nt])


def tree_program(rng, depth, force_d0):
    # Timers/counters occur only in headers, so even GMP data cannot enlarge
    # a CALL budget.  No ordinary instruction touches root-only variables11/12.
    def body(level):
        result = [random_row(rng, range(3, 10), force_d0) for _ in range(rng.randrange(1, 5))]
        if level < depth:
            guard = () if rng.randrange(3) == 0 else (rng.randrange(3, 11),)
            target = () if rng.randrange(3) == 0 else (13+level,)
            call = Call(((level,), guard, target), body(level+1))
            result.insert(rng.randrange(len(result)+1), call)
            if rng.randrange(4) == 0:
                # A sibling reuses the same bounded timer, while its body may
                # still run if an earlier guarded call left that timer intact.
                result.append(Call(((level,), (10,), ()),
                                   (random_row(rng, range(3, 10), force_d0),)))
        return tuple(result)
    root = list(body(0))
    root.insert(0, ((11,), (10,), (12,)))
    root.insert(rng.randrange(1, len(root)+1), ((12,), (), (11,)))
    return tuple(root)


def vectors(rng, mapping, count=6):
    for sample in range(count):
        values = [0]*len(mapping)
        for old, new in mapping.items():
            if sample == 0:
                value = 0
            elif sample == 1:
                value = 1
            elif old < 3:
                value = rng.randrange(4)
            else:
                value = (0 if rng.randrange(4) == 0 else
                         rng.randrange(1, 9)*(1 << rng.randrange(65, 191))+rng.randrange(17))
            values[new] = value
        yield tuple(values)


def walk_children(plan, program, values, report, records, path=()):
    groups, parameters = shape(plan, program, report)
    for steps in HORIZONS:
        projection = checked_projection(plan, program, values, steps, groups, parameters, report)
        if steps == HORIZONS[-1]:
            records.append((path, values, steps, projection))
    for group in groups:
        owned, readonly, nodes, family, _, _ = group
        if solvable(nodes):
            variable = owned[0]
            expected = oracle_first_zero(nodes, values, variable, owned+readonly)
            assert plan.first_zero(values, variable) == expected
            report['first_zero_checks'] += 1
    if parameters:
        variable = parameters[0]
        assert plan.first_zero(values, variable) == (None if values[variable] else 0)
        report['first_zero_checks'] += 1
    for part_index, group in enumerate(groups):
        direct = tuple(node for node in group[2] if isinstance(node, Call))
        for call_index, node in enumerate(direct):
            child = plan.child(part_index, call_index)
            assert child.header == node.header
            mentioned = {v for row in rows(node.body) for role in row for v in role}
            assert set(child.local_to_global) == mentioned
            projected = child.project(values)
            assert projected == tuple(values[v] for v in child.local_to_global)
            child_program = rename(node.body, {v: i for i, v in enumerate(child.local_to_global)})
            assert plan.child(part_index, call_index).analysis.recipe is child.analysis.recipe
            report['child_plans_checked'] += 1
            # Child horizons here are explicit BODY passes, independently of
            # how many passes a particular outer CALL would actually execute.
            walk_children(child.analysis, child_program, projected, report, records,
                          path+((part_index, call_index),))


def recover(pool, pid, limits, records, path, report):
    pool.save(path)
    def known_certificate(flow, leaf):
        if leaf.certificate is None:
            raise AssertionError('proof replay')
        return bool(leaf.certificate)
    with (patch('components._events', side_effect=AssertionError('PID replay')),
          patch('components._split', side_effect=AssertionError('split replay')),
          patch.object(Pool, '_cook_rows', side_effect=AssertionError('matrix compile replay')),
          patch.object(Flow, '_state', side_effect=AssertionError('symbolic replay')),
          patch.object(Flow, 'successor', side_effect=AssertionError('successor replay')),
          patch.object(Flow, '_invariant', known_certificate)):
        restored = Pool().load(path)
        root = restored.analyze(pid, limits)
        before = restored.stats()
        for child_path, values, steps, expected in records:
            plan = root
            for part_index, call_index in child_path:
                plan = plan.child(part_index, call_index).analysis
            assert plan.apply_d0(values, steps) == expected
            report['sqlite_warm_queries'] += 1
        after = restored.stats()
        for key in ('compiles', 'matrices', 'supports', 'nodes', 'matrix_products',
                    'successor_computations', 'symbolic_states', 'symbolic_advances',
                    'words', 'recipes', 'analyses', 'child_plans'):
            assert before.get(key, 0) == after.get(key, 0), ('recovery learned knowledge', key)
    path.unlink()
    report['sqlite_roundtrips'] += 1


def run(args, output):
    starting_hashes = hashes()
    started, rng = perf_counter(), random.Random(args.seed)
    report = dict(status='RUNNING', date_utc=datetime.now(timezone.utc).isoformat(),
                  seed=args.seed, tree_programs=0, random_l0_programs=0,
                  tree_depths={str(i): 0 for i in range(4)}, layouts_checked=0,
                  components_checked=0, component_families=dict(D0=0, delta=0, call=0),
                  literal_evaluations=0, full_evaluations=0, pending_rejections=0,
                  child_plans_checked=0, first_zero_checks=0, sqlite_roundtrips=0,
                  sqlite_warm_queries=0, source_sha256=starting_hashes,
                  python=sys.version, numpy=np.__version__, platform=platform.platform(),
                  environment=dict(executable=sys.executable, sqlite=sqlite3.sqlite_version,
                                   logical_cpus=os.cpu_count(), machine=platform.machine()),
                  command=[sys.executable, 'validate_components.py', '--programs', str(args.programs),
                           '--l0-programs', str(args.l0_programs), '--seed', str(args.seed),
                           '--output', str(output.relative_to(HERE))],
                  scope='Python components, tree projections, explicit child BODY clocks and SQLite; no native execution',
                  method=dict(oracle='independent full literal tree interpreter and independent adjacency/BFS layout',
                              root_horizons=HORIZONS, explicit_body_horizons=HORIZONS,
                              inputs_per_tree=6, positive_data_bits=[65, 194],
                              tree_max_depth=3, timer_labels=[0, 1, 2], timer_values=[0, 3],
                              timers_replenished=False, readonly_label=10, root_only_d0_labels=[11, 12],
                              persistence='every seventeenth tree (rotating all depths) and final L0: fresh Pool, decoding/split/compile/symbolic replay blocked',
                              native_sources='not executed or hashed'))
    # Self-check CALL accounting, skipped entry and guard boundary semantics.
    call = (Call(((0,), (1,), (2,)), (((1,), (), (3,)),)),)
    assert literal(call, (3, 5, 7, 11), 1) == (2, 0, 8, 16)
    assert literal(call, (3, 0, 7, 11), 1) == (3, 0, 7, 11)
    boundary = (Call(((0,), (1,), (2,)), (((1,), (), (3,)), ((3,), (), (1,)))),)
    assert literal(boundary, (3, 5, 7, 11), 1) == (0, 16, 10, 0)
    build = HERE/'build'
    build.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='components_audit_', dir=build) as temporary:
        path = Path(temporary)/'knowledge.sqlite'
        for trial in range(args.programs):
            depth = trial % 4
            raw = tree_program(rng, depth, trial % 5 == 0)
            pid, mapping = encode(raw)
            program = decode(pid)
            assert rename(raw, mapping) == program
            pool = Pool()
            plan = pool.analyze(pid)
            groups, parameters = shape(plan, program, report)
            assert any(group[3] == 'D0' for group in groups)
            records = []
            inputs = tuple(vectors(rng, mapping))
            for values in inputs:
                for steps in HORIZONS:
                    checked_projection(plan, program, values, steps, groups, parameters, report)
            walk_children(plan, program, inputs[-1], report, records)
            if trial % 17 == 0:
                recover(pool, pid, Limits(), records, path, report)
            report['tree_programs'] += 1
            report['tree_depths'][str(depth)] += 1
            if trial % 100 == 99:
                print('trees', trial+1, 'seconds', round(perf_counter()-started, 3), flush=True)
        limits = Limits(max_depth=0)
        for trial in range(args.l0_programs):
            width = rng.randrange(3, 10)
            raw = tuple(random_row(rng, range(width), trial % 4 == 0)
                        for _ in range(rng.randrange(2, 13)))
            pid, mapping = encode(raw, limits=limits)
            program = decode(pid, limits=limits)
            pool = Pool()
            plan = pool.analyze(pid, limits)
            groups, parameters = shape(plan, program, report)
            inputs = tuple(vectors(rng, mapping))
            for values in inputs:
                for steps in HORIZONS:
                    checked_projection(plan, program, values, steps, groups, parameters, report)
            records = []
            walk_children(plan, program, inputs[-1], report, records)
            if trial+1 == args.l0_programs:
                recover(pool, pid, limits, records, path, report)
            report['random_l0_programs'] += 1
    ending_hashes = hashes()
    if starting_hashes != ending_hashes:
        raise RuntimeError('Python source changed during audit: '+', '.join(
            name for name in SOURCES if starting_hashes[name] != ending_hashes[name]))
    report['elapsed_seconds'] = round(perf_counter()-started, 6)
    report['hash_capture'] = 'all executed project Python sources unchanged throughout the audit'
    report['status'] = 'PASS'
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(report, indent=2), flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--programs', type=int, default=400)
    parser.add_argument('--l0-programs', type=int, default=120)
    parser.add_argument('--seed', type=int, default=SEED)
    parser.add_argument('--output', default='Information/components_audit.json')
    args = parser.parse_args()
    if not __debug__:
        parser.error('run without -O or -OO: audit assertions must be enabled')
    if not 1 <= args.programs <= 1000 or not 0 <= args.l0_programs <= 1000:
        parser.error('--programs must be 1..1000; --l0-programs must be 0..1000')
    output = (HERE/args.output).resolve()
    if not output.is_relative_to(HERE):
        parser.error('--output must stay inside the repository')
    run(args, output)


if __name__ == '__main__':
    main()
