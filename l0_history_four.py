"""Fourth-policy refinement restricted to the recurrent branching of a word."""
from l0_classify import ControlLimits, _Deferred, _Work, _cycle, classify_control, project_control
from l0_clocks import matmul
from l0_linear import LinearFlatPlan, LinearUnavailable, _bits, _extend, _pair_graph, _triple_graph
from l0_topology import _components
from l0_words import validate


def _scope(outgoing):
    labels, groups, _ = _components(outgoing)
    branched = tuple(any(sum(labels[target] == i for target in outgoing[node]) > 1
                         for node in group) for i, group in enumerate(groups))
    return labels, groups, branched


def _cycles(outgoing):
    labels, groups, branched = _scope(outgoing)
    if any(branched):
        raise LinearUnavailable('four-policy history still branches')
    for i, group in enumerate(groups):
        first = group[0]
        if len(group) == 1 and first not in outgoing[first]:
            continue
        cycle, node = [first], first
        for _ in range(len(group)-1):
            node = next(target for target in outgoing[node] if labels[target] == i)
            cycle.append(node)
        yield cycle


def _append(path, region):
    if path is None:
        return None
    cone, matrix, pulled = path
    cone = _extend(cone, region.cone, matrix, pulled)
    return None if cone is None else (cone, matmul(region.matrix, matrix), {})


def _path(regions, history):
    first = regions[history[0]]
    path = first.cone, first.matrix, {}
    for policy in history[1:]:
        path = _append(path, regions[policy])
    return path


def _allows(regions, path, policy, work):
    if path is None:
        return False
    cone, matrix, pulled = path
    cone = _extend(cone, regions[policy].cone, matrix, pulled)
    return cone is not None and work.feasible(cone) is not False


def _recipes(report, histories, adjacency, limits):
    states = sum(mask.bit_count() for mask in adjacency)
    if states > 1024:
        raise LinearUnavailable('four-policy history state budget')
    links = tuple(tuple(_bits(mask)) for mask in adjacency)
    labels, _, branched = _scope(links)
    if not any(branched):
        raise LinearUnavailable('three-policy history is already flat')

    def relevant(i, j, k):
        return labels[i] == labels[j] == labels[k] and branched[labels[i]]

    offsets, cursor = [], 0
    for row in links:
        offsets.append(cursor)
        cursor += len(row)
    regions = report.regions
    work = _Work(limits)
    work.retained_bytes = 128*states
    cells = 3*len(report.names)**2
    work.space(cells)
    outgoing, quads, projection = [], [], []
    arcs = 0
    for i, links_i in enumerate(links):
        prefix, prefix_checked = None, False
        for j in links_i:
            trace = (*histories[i], histories[j][-1])
            quad_links = []
            path = None
            checked = False
            for offset, k in enumerate(links[j], offsets[j]):
                if relevant(i, j, k):
                    if not checked:
                        if not prefix_checked:
                            prefix, prefix_checked = _path(regions, histories[i]), True
                        path, checked = _append(prefix, regions[trace[-1]]), True
                    if not _allows(regions, path, histories[k][-1], work):
                        continue
                quad_links.append(offset)
            arcs += len(quad_links)
            if arcs > 131072:
                raise LinearUnavailable('four-policy history edge budget')
            work.retained_bytes += 36*len(quad_links)
            work.space(cells)
            outgoing.append(quad_links)
            quads.append(trace)
            projection.append((i, j))

    def terminal(cycle, work):
        for i, node in enumerate(cycle):
            following = cycle[(i+1) % len(cycle)]
            left, middle = projection[node]
            path = None
            checked = False
            for other in outgoing[node]:
                if other == following:
                    continue
                if relevant(left, middle, projection[other][1]):
                    return False
                if not checked:
                    path, checked = _path(regions, quads[node]), True
                if _allows(regions, path, quads[other][-1], work):
                    return False
        return True

    readers, exits = _Work(limits), _Work(limits)
    count = len(regions)
    for cycle in _cycles(outgoing):
        anchor = 0
        for policy in quads[cycle[0]]:
            anchor = anchor*count+policy
        recipe = _cycle(regions, tuple(quads[node][-1] for node in cycle), readers)
        geometric = recipe.admitted and any(clock.factor > 1 for clock in recipe.clocks)
        yield anchor, recipe, geometric and terminal(cycle, exits)


def cook_history_four(program, width, limits=None, *, control=None, _scratch=None):
    program = validate(program, width)
    limits = limits or ControlLimits()
    report = classify_control(program, width, limits) if control is None else control
    if control is not None and (report.profile != limits.tuple() or
                                (report.program, report.names) != project_control(program)):
        raise LinearUnavailable('control report belongs to a different Word or budget')
    if report.label != 'CLOSED_NONFLAT':
        raise LinearUnavailable('four-policy history requires recurrent branching')
    try:
        pair = _pair_graph(report, limits) if _scratch is None else _scratch.graph(report, limits)
        pairs, links = pair
        if not any(_scope(tuple(tuple(_bits(mask)) for mask in links))[2]):
            raise LinearUnavailable('two-policy history is already flat')
        triples, links = (_triple_graph(report.regions, pairs, links, limits) if _scratch is None else
                          _scratch.triples(report, limits, pair))
        recipes = tuple(_recipes(report, triples, links, limits))
        return LinearFlatPlan(program, width, depth=4, control=report, limits=limits, kind=None,
                              _stage=4, _recipes=recipes, _composed=True)
    except _Deferred as error:
        raise LinearUnavailable(str(error)) from None
