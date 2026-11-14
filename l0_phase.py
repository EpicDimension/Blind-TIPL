"""Integer potentials at the original instruction boundaries of an L0 pass."""

from dataclasses import dataclass

from l0_bounds import _search


@dataclass(frozen=True, slots=True)
class PhaseProof:
    kind: int
    prefix: int
    weights: tuple
    live: tuple
    core: tuple
    mask: int


def _cuts(program):
    masks = tuple((sum(1 << v for v in sources), sum(1 << v for v in guards),
                   sum(1 << v for v in targets), len(sources) == 1 and not guards)
                  for sources, guards, targets in program)
    prefix, start = 0, 0
    while True:
        zeros, cuts = start, []
        for sources, guards, targets, clears in masks:
            dead = bool(zeros & (sources | guards))
            cuts.append((zeros, dead))
            if not dead:
                zeros &= ~targets
                if clears:
                    zeros |= sources
        if zeros == start:
            return prefix, tuple(cuts)
        # Starting at the empty mask and iterating the monotone transformer
        # gives an increasing chain of universally zero coordinates.
        prefix, start = prefix+1, zeros


def _layout(program, width, cuts):
    live, sources, parents = [], set(), [set() for _ in range(width)]
    arcs = [[] for _ in range(width)]
    uses = [set() for _ in range(width)]
    size = len(program)
    for pc, (row, (zeros, dead)) in enumerate(zip(program, cuts)):
        s, g, t = row
        for v in range(width):
            arcs[v].append(not zeros >> v & 1 and (dead or len(s) == 2 or g or v not in s))
        if dead:
            continue
        live.append(row)
        for v in s:
            uses[v].add(pc)
        for v in t:
            uses[v].add((pc+1) % size)
        if len(s) == 2:
            sources.update(s)
        else:
            for v in t:
                parents[v].add(s[0])
    pending = list(sources)
    for v in pending:
        for parent in parents[v]-sources:
            sources.add(parent)
            pending.append(parent)
    return tuple(live), tuple(sorted(sources)), arcs, uses


def _check(program, width, cuts, arcs, core, weights, kind):
    if len(weights) != len(program) or any(len(row) != width for row in weights):
        return False
    if any(type(value) is not int or not 0 <= value <= 16 for row in weights for value in row):
        return False
    if kind == 2 and any(not weights[0][v] and not cuts[0][0] >> v & 1 for v in core):
        return False
    for pc, ((sources, _, targets), (_, dead)) in enumerate(zip(program, cuts)):
        before, after = weights[pc], weights[(pc+1) % len(program)]
        if any(arcs[v][pc] and before[v] < after[v] for v in range(width)):
            return False
        if not dead and sum(before[v] for v in sources)-sum(after[v] for v in targets) < (
                kind == 1 and len(sources) == 2):
            return False
    return True


def _compress(program, cuts, arcs, uses, lower_set, kind):
    size, mapping, width = len(program), {}, 0
    for v, pcs in enumerate(uses):
        if not pcs:
            continue
        if all(arcs[v]):
            for pc in pcs:
                mapping[v, pc] = width
            width += 1
        else:
            for pc in sorted(pcs):
                mapping[v, pc] = width
                width += 1
    lower = bytearray(width)
    for v in lower_set:
        lower[mapping[v, 0]] = 1
    inequalities = set()

    def add(sources, targets, rhs):
        row = [0]*width
        for index in sources:
            row[index] += 1
        for index in targets:
            row[index] -= 1
        if rhs or any(row):
            inequalities.add((tuple(row), rhs))

    for v, pcs in enumerate(uses):
        if len(pcs) < 2 or all(arcs[v]):
            continue
        for start in pcs:
            pc = start
            while arcs[v][pc]:
                pc = (pc+1) % size
                if pc in pcs:
                    add((mapping[v, start],), (mapping[v, pc],), 0)
                    break
    for pc, ((s, _, t), (_, dead)) in enumerate(zip(program, cuts)):
        if not dead:
            after = (pc+1) % size
            add((mapping[v, pc] for v in s), (mapping[v, after] for v in t),
                int(kind == 1 and len(s) == 2))
    ordered = tuple(sorted(inequalities))
    return mapping, tuple(a for a, _ in ordered), tuple(b for _, b in ordered), tuple(lower)


def _expand(mapping, weights, arcs, width, size):
    dense = [[0]*width for _ in range(size)]
    for v, continuity in enumerate(arcs):
        for start in range(size):
            pc = start
            while True:
                index = mapping.get((v, pc))
                if index is not None:
                    dense[start][v] = weights[index]
                    break
                if not continuity[pc]:
                    break
                pc = (pc+1) % size
                if pc == start:
                    break
    return tuple(map(tuple, dense))


def phase_proof(program, width, kind, *, work=65536, stored=None):
    """Find a small exact proof, or check a stored dense witness independently."""
    if (type(kind) is not int or kind not in (1, 2) or not 0 < width <= 64 or
            not program or width*len(program)*max(width, len(program)) > work or
            not any(len(s) == 2 for s, _, _ in program)):
        return None
    prefix, cuts = _cuts(program)
    live, core, arcs, uses = _layout(program, width, cuts)
    if stored is None:
        required = tuple(v for v in core if not cuts[0][0] >> v & 1) if kind == 2 else ()
        for v in required:
            uses[v].add(0)
        mapping, rows, rhs, lower = _compress(program, cuts, arcs, uses, required, kind)
        if len(rows)*len(lower) > work:
            return None
        for bound in (1, 2, 4, 8, 16):
            small = _search(rows, rhs, bound, lower, max_nodes=256, max_work=work)
            if small is not None:
                weights = _expand(mapping, small, arcs, width, len(program))
                break
        else:
            return None
    else:
        saved_prefix, weights = stored
        if type(saved_prefix) is not int or saved_prefix != prefix:
            return None
        if type(weights) is not tuple or any(type(row) is not tuple for row in weights):
            return None
    if not _check(program, width, cuts, arcs, core, weights, kind):
        return None
    return PhaseProof(kind, prefix, weights, live if kind == 2 else (), core if kind == 2 else (),
                      sum(1 << v for v in core) if kind == 2 else 0)
