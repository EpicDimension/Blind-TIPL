"""Potential producer topology of any L0 word; no PID or census dependency.

These labels describe paths, not actual execution or solver eligibility.
Guards and the original PC can disable a path. Delta source consumption is
reported separately; the positive producer graph follows sources to targets.
"""
from l0_words import validate


def _components(adjacency):
    n = len(adjacency)
    reverse = [set() for _ in range(n)]
    for i, targets in enumerate(adjacency):
        for target in targets:
            reverse[target].add(i)
    visited, order = set(), []
    for start in range(n):
        if start in visited:
            continue
        visited.add(start)
        stack = [(start, iter(adjacency[start]))]
        while stack:
            node, following = stack[-1]
            target = next(following, None)
            if target is None:
                order.append(node)
                stack.pop()
            elif target not in visited:
                visited.add(target)
                stack.append((target, iter(adjacency[target])))
    ids, groups = [-1]*n, []
    for start in reversed(order):
        if ids[start] >= 0:
            continue
        group, stack = [], [start]
        ids[start] = len(groups)
        while stack:
            node = stack.pop()
            group.append(node)
            for target in reverse[node]:
                if ids[target] < 0:
                    ids[target] = len(groups)
                    stack.append(target)
        groups.append(tuple(sorted(group)))
    groups.sort()
    for identifier, group in enumerate(groups):
        for variable in group:
            ids[variable] = identifier
    return tuple(ids), tuple(groups), reverse


def _reach(adjacency, starts):
    pending = list(starts)
    reached = set(pending)
    for node in pending:
        for target in adjacency[node]:
            if target not in reached:
                reached.add(target)
                pending.append(target)
    return reached


def describe_topology(program, width):
    program = validate(program, width)
    ordinary, producer = [set() for _ in range(width)], [set() for _ in range(width)]
    deltas = []
    consumed, targets, guards = set(), set(), set()
    for pc, (source, guard, destination) in enumerate(program):
        consumed.update(source)
        targets.update(destination)
        guards.update(guard)
        for variable in source:
            producer[variable].update(destination)
            if len(source) == 1:
                ordinary[variable].update(destination)
        if len(source) == 2:
            deltas.append(pc)
    ordinary_ids, ordinary_scc, reverse = _components(ordinary)
    ids, producer_scc, _ = _components(producer)
    cyclic = {v for group in ordinary_scc
              if len(group) > 1 or group[0] in ordinary[group[0]] for v in group}
    bank_ancestors = _reach(reverse, (v for pc in deltas for v in program[pc][0]))
    background = bool(cyclic & bank_ancestors)
    returns = tuple(pc for pc in deltas
                    if any(ids[source] == ids[target]
                           for source in program[pc][0] for target in program[pc][2]))
    broad = ('D0' if not deltas else
             'background_cycle_and_delta_producer_return' if background and returns else
             'background_cycle_without_delta_producer_return' if background else
             'delta_producer_return_without_background_cycle' if returns else
             'no_producer_recurrence')
    d1_banks = None
    if len(deltas) == 1:
        source, _, destination = program[deltas[0]]
        returned = _reach(ordinary, destination)
        labels = []
        for bank in source:
            r = bank in returned
            e = bool(cyclic & _reach(reverse, (bank,)))
            labels.append(('R' if r else '')+('E' if e else '') or 'N')
        d1_banks = tuple(sorted(labels))
    delta_groups = {}
    for pc in returns:
        for source in program[pc][0]:
            if any(ids[source] == ids[target] for target in program[pc][2]):
                delta_groups.setdefault(ids[source], set()).add(pc)
    return dict(width=width, instructions=len(program), deltas=len(deltas), broad=broad,
                d1_banks=d1_banks, ordinary_cycles=tuple(group for group in ordinary_scc
                if len(group) > 1 or group[0] in ordinary[group[0]]),
                delta_producer_returns=returns,
                delta_return_groups=tuple(sorted(tuple(sorted(group)) for group in delta_groups.values())),
                mutable_guards=tuple(sorted(guards & consumed)),
                monotone_guards=tuple(sorted((guards-consumed) & targets)),
                immutable_guards=tuple(sorted(guards-consumed-targets)),
                delta_writes=tuple((pc, tuple(sorted(program[pc][0]+program[pc][2]))) for pc in deltas),
                meaning='potential producer topology; not a termination or speed certificate')


__all__ = ['describe_topology']
