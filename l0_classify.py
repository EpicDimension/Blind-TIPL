"""Closed, budgeted original-PC control graphs for arbitrary L0 words.

Only exact integer elimination may remove a region or transition.  An unknown
cone keeps its edge.  Exhausting the *whole graph* budget returns DEFERRED,
never a closed subgraph.  This is a structural certificate, not admission of a
runtime accelerator.  The owner caches one report per Word/profile.
"""
from collections import Counter
from dataclasses import dataclass
from math import gcd
from operator import neg

from l0_clocks import Clock, dot, identity, matmul, rowmul
from l0_words import validate


@dataclass(frozen=True, slots=True)
class ControlLimits:
    leaves: int = 128
    queries: int = 50000
    pairs: int = 256
    rows: int = 128
    coefficient_bits: int = 128
    cells: int = 65536
    work: int = 4000000
    cached_cones: int = 4096
    clock_bits: int = 2048
    bytes: int = 16 << 20

    def __post_init__(self):
        if any(type(v) is not int or v < 0 for v in self.tuple()):
            raise ValueError('invalid L0 control budget')

    def tuple(self):
        return (self.leaves, self.queries, self.pairs, self.rows,
                self.coefficient_bits, self.cells, self.work,
                self.cached_cones, self.clock_bits, self.bytes)


def normal(row, equality=False):
    divisor = gcd(*row)
    if not divisor:
        return ()
    if equality and next(v for v in row if v) < 0:
        divisor = -divisor
    if divisor == 1:
        return row if type(row) is tuple else tuple(row)
    return tuple(v//divisor for v in row)


@dataclass(frozen=True, slots=True)
class Cone:
    inequalities: tuple
    equalities: tuple = ()

    def inequality(self, row, strict):
        row = normal(row)
        if not row:
            return None if strict else self
        opposite = tuple(-v for v in row)
        canonical = row if next(v for v in row if v) > 0 else opposite
        if canonical in self.equalities:
            return None if strict else self
        inequalities = dict(self.inequalities)
        if opposite in inequalities:
            if strict or inequalities[opposite]:
                return None
            del inequalities[opposite]
            return Cone(tuple(sorted(inequalities.items())),
                        tuple(sorted((*self.equalities, canonical))))
        inequalities[row] = inequalities.get(row, False) or bool(strict)
        return Cone(tuple(sorted(inequalities.items())), self.equalities)

    def equality(self, row):
        row = normal(row, True)
        if not row or row in self.equalities:
            return self
        inequalities = dict(self.inequalities)
        for form in (row, tuple(-v for v in row)):
            if inequalities.get(form, False):
                return None
            inequalities.pop(form, None)
        return Cone(tuple(sorted(inequalities.items())),
                    tuple(sorted((*self.equalities, row))))

    def matches(self, values):
        return (all(dot(row, values) >= int(strict)
                    for row, strict in self.inequalities) and
                all(dot(row, values) == 0 for row in self.equalities))


_MISSING = object()


class _Deferred(Exception):
    pass


class _Work:
    __slots__ = ('limits', 'counts', 'cache', 'retained_bytes', 'cache_bytes', 'clocks')

    def __init__(self, limits):
        self.limits, self.counts, self.cache = limits, Counter(), {}
        self.retained_bytes = self.cache_bytes = 0
        self.clocks = {}

    def charge(self, amount=1):
        self.counts['work'] += amount
        if self.counts['work'] > self.limits.work:
            raise _Deferred('CONTROL_WORK_BUDGET')

    def space(self, temporary_cells=0, objects=0, bits=None):
        # Conservative simultaneous live tuples/integers. Called *before*
        # constructing matrices or a growing leaf frontier. The cone memo is
        # optional and can stop admitting without evicting accepted knowledge.
        bits = self.limits.coefficient_bits if bits is None else bits
        estimate = (self.retained_bytes+temporary_cells*(40+(bits+7)//8)+
                    128*objects+self.cache_bytes)
        self.counts['peak_temp_bytes_bound'] = max(
            self.counts['peak_temp_bytes_bound'], estimate)
        if estimate > self.limits.bytes:
            raise _Deferred('CONTROL_TEMP_BYTE_BUDGET')

    def feasible(self, cone, *, primitive=False):
        known = self.cache.get(cone, _MISSING)
        if known is not _MISSING:
            self.counts['cone_hits'] += 1
            return known
        self.counts['queries'] += 1
        if self.counts['queries'] > self.limits.queries:
            raise _Deferred('CONTROL_QUERY_BUDGET')
        result = _feasible(cone, self, primitive=primitive)
        self.counts['infeasible' if result is False else
                    'feasible' if result is True else 'unknown_conservative'] += 1
        cache_cost = 128+sum(80+len(row)*(40+(self.limits.coefficient_bits+7)//8)
                             for row, _ in cone.inequalities)+sum(
                                 64+len(row)*(40+(self.limits.coefficient_bits+7)//8)
                                 for row in cone.equalities)
        if (len(self.cache) < self.limits.cached_cones and
                self.cache_bytes+cache_cost <= self.limits.bytes//2):
            self.cache[cone] = result
            self.cache_bytes += cache_cost
        return result


def _feasible(cone, work, *, primitive=False):
    """Exact FM; primitive=True requires rows from normalized internal builders.

    None retains the branch, including on overflow.
    """
    limits, rows, equalities = work.limits, {}, list(cone.equalities)

    def add(destination, row, strict, primitive=False):
        if not primitive:
            row = normal(row)
        if not row:
            return not strict
        opposite = tuple(-v for v in row)
        if opposite in destination and (strict or destination[opposite]):
            return False
        destination[row] = destination.get(row, False) or strict
        return True

    for row, strict in cone.inequalities:
        if not add(rows, row, strict, primitive):
            return False
    n = len(next(iter(rows))) if rows else len(equalities[0]) if equalities else 0
    columns = list(range(n))
    bit_limit = limits.coefficient_bits

    def fits(row):
        return not row or max(row).bit_length() <= bit_limit and min(row).bit_length() <= bit_limit

    while equalities:
        work.charge()
        equalities.sort(key=lambda row: sum(bool(v) for v in row))
        equality = equalities.pop(0)
        if not primitive:
            equality = normal(equality)
        if not equality:
            continue
        pivot = next(i for i, v in enumerate(equality) if v)
        columns.remove(pivot)
        coefficient = equality[pivot]
        factor, sign = abs(coefficient), 1 if coefficient > 0 else -1
        fresh = {}
        for row, strict in rows.items():
            work.charge(n)
            transformed = (tuple(factor*a-sign*row[pivot]*b
                                 for a, b in zip(row, equality))
                           if row[pivot] else row)
            if not fits(transformed):
                return None
            # The initial insert and every generated row are normalized.
            # A row without this pivot coefficient retains that exact form.
            if not add(fresh, transformed, strict, not row[pivot]):
                return False
        rows = fresh
        equalities = [normal(tuple(factor*a-sign*row[pivot]*b
                                   for a, b in zip(row, equality)))
                      if row and row[pivot] else row for row in equalities]
        equalities = [row for row in equalities if row]
        if not all(map(fits, equalities)):
            return None
        work.counts['equality_pivots'] += 1
    pairs_used = 0
    while any(rows.values()):
        work.charge(len(rows)*max(1, n))
        if len(rows) > limits.rows or not all(map(fits, rows)):
            return None
        choices = []
        for j in columns:
            positive = negative = 0
            for row in rows:
                value = row[j]
                if value > 0:
                    positive += 1
                elif value < 0:
                    negative += 1
            if positive or negative:
                choices.append((positive*negative, positive+negative, j))
        if not choices:
            return False
        pairs, _, pivot = min(choices)
        if pairs_used+pairs > limits.pairs:
            return None
        # Both the untouched rows and the new combinations have zero here.
        columns.remove(pivot)
        fresh = {row: strict for row, strict in rows.items() if not row[pivot]}
        if pairs:
            positive = [(row, strict, row[pivot]) for row, strict in rows.items() if row[pivot] > 0]
            negative = [(row, strict, -row[pivot]) for row, strict in rows.items() if row[pivot] < 0]
            for a, sa, ap in positive:
                for b, sb, bp in negative:
                    work.charge(n)
                    pairs_used += 1
                    row = tuple(bp*av+ap*bv for av, bv in zip(a, b))
                    if not add(fresh, row, sa or sb):
                        return False
        rows = fresh
        work.counts['projection_pivots'] += 1
    work.counts['pairs'] += pairs_used
    return True


@dataclass(frozen=True, slots=True)
class Region:
    matrix: tuple
    cone: Cone
    postwrite: frozenset
    decisions: tuple = ()


def _rows_bytes(rows):
    # Existing coefficients are charged at their actual width, separately from
    # a conservative bound on coefficients in the next temporary product.
    return sum(64+8*len(row)+sum(32+(v.bit_length()+7)//8 for v in row if v)
               for row in rows)


def project_control(program):
    names = tuple(sorted({v for source, guard, _ in program for v in source+guard}))
    mapping = {v: i for i, v in enumerate(names)}
    rows = tuple(tuple(tuple(mapping[v] for v in role if v in mapping)
                       for role in row) for row in program)
    return rows, names


def _branching_witness(program, values):
    """Prove a branching SCC using concrete transitions on canonical leaves."""
    from l0_dynamic import policy_pass
    from l0_words import compile_leaf

    projected, names = project_control(program)
    width = len(names)
    if not width:
        return False
    increasing = tuple(range(1, width+1))
    samples = ((1,)*width, increasing, increasing[::-1])
    start = tuple(values[i] for i in names)
    if max(start).bit_length() <= 128 and start not in samples:
        samples = (start, *samples)

    def branching(paths):
        ids, adjacency = {}, []
        for path in paths:
            previous = None
            for key in path:
                node = ids.get(key)
                if node is None:
                    node = ids[key] = len(adjacency)
                    adjacency.append(0)
                if previous is not None:
                    adjacency[previous] |= 1 << node
                previous = node
        return any(row & (row-1) for row in adjacency) and bool(graph_class(adjacency)[3])

    paths, states = [], []
    for sample in samples:
        path, trace = [], []
        x = list(sample)
        for _ in range(7):
            trace.append(tuple(x))
            path.append(policy_pass(projected, x))
        paths.append(path)
        states.append(trace)
    if not branching(paths):
        return False

    # Numeric policies nominate a witness. A zero that occurs only on a
    # particular input may distinguish numeric policies but not Flat leaves.
    decisions = {}

    def leaf(x):
        key = decisions.get(x)
        if key is None:
            key = decisions[x] = compile_leaf(projected, width, x).decisions
        return key

    return branching(map(leaf, trace) for trace in states)


def _regions(program, width, work, initial=None):
    basis = identity(width)
    zero = (0,)*width
    forms = {}

    def intern(row):
        return forms.setdefault(row, row)

    current = (Region(basis if initial is None else initial,
                      Cone(tuple((row, False) for row in basis)), frozenset()),)
    for sources, guards, targets in program:
        # Only simultaneously live rows enter this temporary interner. Rows
        # from discarded prefix branches cannot accumulate across a long word.
        forms = {row: row for region in current for row in
                 (*region.matrix, *region.postwrite)}
        forms[zero] = zero
        following = []
        for region in current:
            work.charge(width)
            front = len(current)+len(following)+4
            work.space(front*(width*width+width*(width+7*len(program))), front)
            if any(not any(region.matrix[v]) for v in sources):
                following.append(region)
                continue
            enabled = [region]
            for guard in guards:
                active = []
                for prefix in enabled:
                    row = prefix.matrix[guard]
                    off = prefix.cone.equality(row)
                    if off is not None:
                        choices = prefix.decisions+((False,) if any(row) else ())
                        following.append(Region(prefix.matrix, off, prefix.postwrite, choices))
                    on = prefix.cone.inequality(row, True)
                    if on is not None:
                        active.append(Region(prefix.matrix, on, prefix.postwrite,
                                             prefix.decisions+(True,)))
                enabled = active
            for prefix in enabled:
                if len(sources) == 1:
                    variants = ((sources[0], prefix.cone, prefix.decisions),)
                else:
                    a, b = sources
                    difference = tuple(y-x for x, y in zip(prefix.matrix[a], prefix.matrix[b]))
                    left = prefix.cone.inequality(difference, False)
                    right = prefix.cone.inequality(tuple(-v for v in difference), True)
                    variants = tuple((source, cone, prefix.decisions+
                                      ((positive,) if any(difference) else ()))
                                     for source, cone, positive in ((a, left, False), (b, right, True))
                                     if cone is not None)
                for selected, cone, choices in variants:
                    front = len(current)+len(following)+1
                    work.space(front*(width*width+width*(width+7*len(program))), front)
                    work.charge(width*width)
                    state = list(prefix.matrix)
                    amount = state[selected]
                    for v in sources:
                        state[v] = (zero if v == selected else
                                    intern(tuple(a-b for a, b in zip(state[v], amount))))
                    for v in targets:
                        state[v] = intern(tuple(a+b for a, b in zip(state[v], amount)))
                    if any(v.bit_length() > work.limits.coefficient_bits
                           for row in state for v in row):
                        raise _Deferred('CONTROL_COEFFICIENT_BUDGET')
                    readers = prefix.postwrite | frozenset(state[v] for v in sources+targets)
                    following.append(Region(tuple(state), cone, readers, choices))
        # Equivalent leaves share matrices/cones; union their observational rows.
        unique = {}
        for region in following:
            key = region.matrix, region.cone, region.decisions
            unique[key] = unique.get(key, frozenset()) | region.postwrite
        current = tuple(Region(matrix, cone, readers, choices)
                        for (matrix, cone, choices), readers in unique.items()
                        if work.feasible(cone, primitive=True) is not False)
        work.counts['peak_leaves'] = max(work.counts['peak_leaves'], len(current))
        if len(current) > work.limits.leaves:
            raise _Deferred('CONTROL_LEAF_BUDGET')
        if len(current)*width*width > work.limits.cells:
            raise _Deferred('CONTROL_CELL_BUDGET')
    return current


def _edge_row_index(regions, work):
    if len(regions) < 4:
        return None
    width = len(regions[0].matrix)
    forms = sum(len(region.cone.inequalities)+len(region.cone.equalities)
                for region in regions)
    limits = work.limits
    transformed_bits = 2*limits.coefficient_bits+width.bit_length()
    # Leave room for the ordinary transformed rows, the additional signed
    # rows for a single left region, and an index borrowing existing tuples.
    scratch = (forms*(256+width*(80+(limits.coefficient_bits+7)//8+
                                  (transformed_bits+7)//8))+
               (128+96*width)*len(regions)+256)
    if work.retained_bytes+max(work.cache_bytes, limits.bytes//2)+scratch > limits.bytes:
        return None
    rows = {row: row for region in regions for row in region.matrix}
    for region in regions:
        rows.update((row, row) for row in region.cone.equalities)
        rows.update((row, row) for row, _ in region.cone.inequalities)
    return rows


def _edge_forms(row, row_index=None):
    if not row:
        return (), (), ()
    opposite = tuple(map(neg, row))
    if row_index is not None:
        row = row_index.get(row, row)
        opposite = row_index.get(opposite, opposite)
    canonical = row if next(filter(None, row)) > 0 else opposite
    return row, opposite, canonical


def _edges(regions, work, reject_nonflat=False):
    adjacency = []
    # The diagnostic classifier still closes the whole graph. The Flat
    # constructor can reject sooner: adding edges cannot make a branching SCC
    # simple again. Only keep proved feasible edges in this partial witness.
    witnessed = [] if reject_nonflat and len(regions) >= 16 else None
    row_index = _edge_row_index(regions, work)
    for left in regions:
        transformed = {}
        mask = 0
        witness = 0

        def transform(row):
            known = transformed.get(row, _MISSING)
            if known is _MISSING:
                work.charge(len(row)*len(row))
                work.space((len(transformed)+1)*len(row), len(regions))
                known = normal(rowmul(row, left.matrix))
                if row_index is not None:
                    known = _edge_forms(known, row_index)
                transformed[row] = known
            return _edge_forms(known) if row_index is None else known

        left_rows, left_equalities = dict(left.cone.inequalities), set(left.cone.equalities)
        for j, right in enumerate(regions):
            work.counts['edge_tests'] += 1
            inequalities, equalities = left_rows.copy(), left_equalities.copy()
            impossible = False
            for row, strict in right.cone.inequalities:
                row, opposite, canonical = transform(row)
                if not row:
                    if strict:
                        impossible = True
                        break
                    continue
                if canonical in equalities:
                    if strict:
                        impossible = True
                        break
                    continue
                if opposite in inequalities:
                    if strict or inequalities[opposite]:
                        impossible = True
                        break
                    del inequalities[opposite]
                    equalities.add(canonical)
                else:
                    inequalities[row] = inequalities.get(row, False) or strict
            if not impossible:
                for row in right.cone.equalities:
                    row, opposite, canonical = transform(row)
                    if not row:
                        continue
                    if canonical in equalities:
                        continue
                    if canonical is opposite:
                        opposite = row
                    if inequalities.get(canonical, False) or inequalities.get(opposite, False):
                        impossible = True
                        break
                    inequalities.pop(canonical, None)
                    inequalities.pop(opposite, None)
                    equalities.add(canonical)
            if impossible:
                work.counts['direct_edge_contradictions'] += 1
                continue
            cone = Cone(tuple(sorted(inequalities.items())), tuple(sorted(equalities)))
            feasible = work.feasible(cone, primitive=True)
            if feasible is not False:
                mask |= 1 << j
                if witnessed is not None and feasible is True:
                    witness |= 1 << j
        adjacency.append(mask)
        if witnessed is not None:
            witnessed.append(witness)
            size = len(witnessed)
            if size >= 8 and size & (size-1) == 0 and size < len(regions):
                prefix = (1 << size)-1
                if graph_class(tuple(row & prefix for row in witnessed))[3]:
                    raise _Deferred('CONTROL_NONFLAT_WITNESS')
    return tuple(adjacency)


def _linear_graph_class(adjacency):
    from l0_topology import _components

    outgoing = []
    for row in adjacency:
        targets = []
        while row:
            bit = row & -row
            targets.append(bit.bit_length()-1)
            row ^= bit
        outgoing.append(tuple(targets))
    labels, components, _ = _components(outgoing)
    cycles, complex_cycles = [], []
    for component, members in enumerate(components):
        first = members[0]
        if len(members) == 1 and not adjacency[first] >> first & 1:
            continue
        following = {}
        for node in members:
            targets = tuple(target for target in outgoing[node] if labels[target] == component)
            if len(targets) != 1:
                complex_cycles.append(members)
                break
            following[node] = targets[0]
        else:
            # Every vertex in this SCC has one internal outgoing edge.
            # Strong connectivity makes those edges one simple cycle.
            cycle, node = [first], first
            for _ in range(len(members)-1):
                node = following[node]
                cycle.append(node)
            cycles.append(tuple(cycle))
    label = ('CLOSED_NONFLAT' if complex_cycles else
             'CLOSED_FLAT' if cycles else 'CLOSED_ACYCLIC')
    return label, components, tuple(cycles), tuple(complex_cycles)


def _bitset_graph_class(adjacency):
    n = len(adjacency)
    reach = [mask | (1 << i) for i, mask in enumerate(adjacency)]
    for k in range(n):
        for i in range(n):
            if reach[i] >> k & 1:
                reach[i] |= reach[k]
    pending, components, cycles, complex_cycles = (1 << n)-1, [], [], []
    while pending:
        i = (pending & -pending).bit_length()-1
        members = tuple(j for j in range(n) if reach[i] >> j & 1 and reach[j] >> i & 1)
        mask = sum(1 << j for j in members)
        pending &= ~mask
        components.append(members)
        if len(members) == 1 and not adjacency[i] >> i & 1:
            continue
        if any((adjacency[j] & mask).bit_count() != 1 or
               sum(bool(adjacency[k] >> j & 1) for k in members) != 1 for j in members):
            complex_cycles.append(members)
            continue
        ordered, node = [], i
        while node not in ordered:
            ordered.append(node)
            node = (adjacency[node] & mask).bit_length()-1
        if node != i or len(ordered) != len(members):
            raise AssertionError('invalid simple control cycle')
        cycles.append(tuple(ordered))
    label = ('CLOSED_NONFLAT' if complex_cycles else
             'CLOSED_FLAT' if cycles else 'CLOSED_ACYCLIC')
    return label, tuple(components), tuple(cycles), tuple(complex_cycles)


def graph_class(adjacency):
    n = len(adjacency)
    # Wide sparse policy histories benefit from linear SCC traversal. Keep
    # the bitset closure for small or dense reports and partial witnesses.
    if n >= 64 and sum(row.bit_count() for row in adjacency) <= 12*n:
        return _linear_graph_class(adjacency)
    return _bitset_graph_class(adjacency)


@dataclass(frozen=True, slots=True)
class CycleRecipe:
    nodes: tuple
    matrix: tuple
    predicates: tuple
    readers: tuple
    warm: int
    period: int
    clocks: tuple
    admitted: bool


def _cycle(regions, cycle, work):
    n = len(regions[cycle[0]].matrix)
    prefix, predicates, readers = identity(n), [], []
    for position, index in enumerate(cycle):
        region = regions[index]
        work.charge(n**3)
        work.space(n*n+(len(predicates)+len(readers)+
                        len(region.cone.inequalities)+len(region.cone.equalities)+
                        len(region.postwrite)+n)*n, bits=work.limits.clock_bits)
        predicates.extend((rowmul(row, prefix) if position else row, 'GT' if strict else 'GE')
                          for row, strict in region.cone.inequalities)
        predicates.extend((rowmul(row, prefix) if position else row, 'EQ')
                          for row in region.cone.equalities)
        readers.extend(rowmul(row, prefix) if position else row for row in region.postwrite)
        prefix = matmul(region.matrix, prefix) if position else region.matrix
        readers.extend(prefix)  # Every core variable at every full-pass boundary.
    predicates = tuple(dict.fromkeys(predicates))
    readers = tuple(dict.fromkeys(readers))
    forms = tuple(dict.fromkeys(tuple(row for row, _ in predicates)+readers))
    powers = [identity(n), prefix]

    def getpower(k):
        while k >= len(powers):
            work.charge(n**3)
            max_bits = (max((v.bit_length() for row in prefix for v in row), default=0)+
                        max((v.bit_length() for row in powers[-1] for v in row), default=0)+
                        max(1, n).bit_length())
            work.space((len(powers)+1)*n*n+len(forms)*n*2, bits=max_bits)
            following = matmul(prefix, powers[-1])
            if any(v.bit_length() > work.limits.clock_bits for row in following for v in row):
                return None
            powers.append(following)
        return powers[k]

    for warm, period in ((0, 1), (n, 1), (n, 2), (n, 3), (n, 4), (n, 6), (n, 8), (n, 12)):
        if getpower(warm+2*period) is None:
            break
        clocks = []
        for form in forms:
            a = rowmul(form, powers[warm]) if warm else form
            b = rowmul(form, powers[warm+period])
            c = rowmul(form, powers[warm+2*period])
            drift = tuple(y-x for x, y in zip(a, b))
            following = tuple(y-x for x, y in zip(b, c))
            work.charge(n*n)
            if any(drift):
                j = next(i for i, v in enumerate(drift) if v)
                factor, remainder = divmod(following[j], drift[j])
                if remainder or factor < 0 or any(y != factor*x for x, y in zip(drift, following)):
                    break
            elif any(following):
                break
            else:
                factor = 0
            work.space((len(powers)+1)*n*n+len(forms)*n*2+
                       (len(clocks)+1)*2*n*period, bits=work.limits.clock_bits)
            bases = (a, *(rowmul(form, powers[warm+r]) for r in range(1, period)))
            drifts = (drift, *(tuple(y-x for x, y in zip(
                bases[r], rowmul(form, powers[warm+r+period]))) for r in range(1, period)))
            clock = Clock(warm, period, factor, bases, drifts)
            clocks.append(clock)
        else:
            clocks = tuple(work.clocks.setdefault(clock, clock) for clock in clocks)
            work.retained_bytes += (256+_rows_bytes(prefix)+_rows_bytes(forms)+
                                    sum(80+_rows_bytes(clock.bases)+_rows_bytes(clock.drifts)
                                        for clock in clocks))
            return CycleRecipe(cycle, prefix, predicates, readers, warm, period, clocks, True)
    return CycleRecipe(cycle, prefix, predicates, readers, 0, 0, (), False)


@dataclass(frozen=True, slots=True)
class ControlReport:
    label: str
    reason: object
    names: tuple
    regions: tuple
    adjacency: tuple
    components: tuple
    cycles: tuple
    complex_cycles: tuple
    recipes: tuple
    work: dict
    profile: tuple
    program: tuple

    @property
    def closed(self):
        return self.label != 'DEFERRED'

    @property
    def flat(self):
        return self.label in ('CLOSED_FLAT', 'CLOSED_ACYCLIC')

    @property
    def all_clocks(self):
        return self.flat and all(recipe.admitted for recipe in self.recipes)

    def describe(self):
        return dict(control=self.label, reason=self.reason, closed=self.closed,
                    flat=self.flat, all_clocks=self.all_clocks, core_width=len(self.names),
                    leaves=len(self.regions), edges=sum(mask.bit_count() for mask in self.adjacency),
                    simple_cycles=len(self.cycles), complex_cycles=len(self.complex_cycles),
                    accelerated_certificate=False, work=self.work, profile=self.profile)


def classify_control(program, width, limits=None, *, _reject_nonflat=False, _initial=None):
    """Compile the whole all-input graph once, or explicitly defer it.

    Store this immutable report on the structural Word.  Passing a new limits
    profile is an explicit request to retry.  Query values and T are absent.
    """
    program = validate(program, width)
    limits = limits or ControlLimits()
    if not isinstance(limits, ControlLimits):
        raise TypeError('limits must be ControlLimits')
    projected, names = project_control(program)
    work = _Work(limits)
    regions = adjacency = components = cycles = complex_cycles = recipes = ()
    try:
        n = len(names)
        if not limits.leaves or n*n > limits.cells:
            raise _Deferred('CONTROL_INITIAL_BUDGET')
        work.space(2*n*n+n*(n+7*len(projected)), 1)
        regions = _regions(projected, n, work, _initial)
        work.retained_bytes = sum(256+_rows_bytes(region.matrix)+
                                  _rows_bytes(tuple(row for row, _ in region.cone.inequalities))+
                                  _rows_bytes(region.cone.equalities)+_rows_bytes(region.postwrite)
                                  for region in regions)
        work.space(objects=len(regions))
        adjacency = _edges(regions, work, _reject_nonflat)
        label, components, cycles, complex_cycles = graph_class(adjacency)
        if label != 'CLOSED_NONFLAT':
            recipes = tuple(_cycle(regions, cycle, work) for cycle in cycles)
        return ControlReport(label, None, names, regions, adjacency, components,
                             cycles, complex_cycles, recipes, dict(work.counts), limits.tuple(), projected)
    except _Deferred as exc:
        # Partial leaves/edges cannot justify closure. Keep a compact failure.
        return ControlReport('DEFERRED', str(exc), names, (), (), (), (), (), (),
                             dict(work.counts), limits.tuple(), projected)


__all__ = ['ControlLimits', 'ControlReport', 'CycleRecipe', 'Cone', 'Region',
           'classify_control', 'graph_class', 'project_control']
