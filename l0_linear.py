"""Exact flat L0 control when all cycle readers are constant or affine."""

from dataclasses import dataclass, replace
from math import isqrt

from l0_classify import (ControlLimits, _Deferred, _Work, _cycle,
                         classify_control, graph_class, project_control)
from l0_clocks import Clock, dot, identity, matmul, matvec, power_apply, rowmul, scalar_sum
from l0_extended import (algebra_certificate, algebra_date, algebra_power, early_geometric,
                         fast_legacy, geometric_first, invariant_faces)
from l0_flat import _selector
from l0_words import compile_leaf, validate


class LinearUnavailable(ValueError):
    """No all-input linear calendar was proved within the control profile."""


class _OutputBudget(Exception):
    pass


@dataclass(frozen=True, slots=True)
class _Polynomial:
    warm: int
    period: int
    bases: tuple
    drifts: tuple
    seconds: tuple


def _polynomial_first(a, b, c, relation):
    if not c:
        return _first(a, b, relation)
    if relation == 'EQ':
        return 0 if a else 1 if b else 2
    if relation == 'STOP':
        if not a:
            return 0
        linear = 2*b-c
        discriminant = linear*linear-8*a*c
        if discriminant < 0:
            return None
        root = isqrt(discriminant)
        if root*root != discriminant:
            return None
        candidates = (divmod(-linear-root, 2*c), divmod(-linear+root, 2*c))
        return min((k for k, rest in candidates if k >= 0 and not rest), default=None)
    if relation == 'GE':
        a += 1
    if a <= 0:
        return 0
    linear = 2*b-c
    discriminant = linear*linear-8*a*c
    if c > 0:
        if b >= 0 or discriminant < 0:
            return None
        k = (-linear-isqrt(discriminant)+2*c-1)//(2*c)
        return k if k >= 0 and a+b*k+c*k*(k-1)//2 <= 0 else None
    k = (linear+isqrt(discriminant))//(-2*c)
    return k+int(a+b*k+c*k*(k-1)//2 > 0)


def _quadratic_recipe(recipe, work):
    """Certify M**h (M**p-I)**3=0, then form all phase reader differences."""
    matrix = recipe.matrix
    n = len(matrix)
    forms = tuple(dict.fromkeys(tuple(row for row, _ in recipe.predicates)+recipe.readers))
    powers = [identity(n), matrix]
    max_bits = work.limits.clock_bits

    def extend(count):
        while len(powers) <= count:
            work.charge(n**3)
            work.space((len(powers)+1)*n*n+len(forms)*n*3, bits=max_bits)
            following = matmul(matrix, powers[-1])
            if any(abs(v).bit_length() > max_bits for row in following for v in row):
                return False
            powers.append(following)
        return True

    for period in (1, 2, 3, 4, 6, 8, 12):
        warm = n
        if not extend(warm+3*period):
            break
        work.charge(n*n)
        blocks = [powers[warm+i*period] for i in range(4)]
        if any(d-3*c+3*b-a for rows in zip(*blocks) for a, b, c, d in zip(*rows)):
            continue
        clocks = []
        for form in forms:
            work.charge(3*period*n*n)
            work.space(len(powers)*n*n+(len(clocks)+1)*3*n*period, bits=max_bits)
            bases, drifts, seconds = [], [], []
            for r in range(period):
                a, b, c = (rowmul(form, powers[warm+r+k*period]) for k in range(3))
                bases.append(a)
                drifts.append(tuple(y-x for x, y in zip(a, b)))
                seconds.append(tuple(z-2*y+x for x, y, z in zip(a, b, c)))
            clocks.append(_Polynomial(warm, period, tuple(bases), tuple(drifts), tuple(seconds)))
        work.retained_bytes += len(forms)*period*n*3*48
        return replace(recipe, warm=warm, period=period, clocks=tuple(clocks), admitted=True)
    raise LinearUnavailable('cycle lacks quadratic readers')


def _first(base, drift, kind):
    if kind == 'STOP':
        if not base:
            return 0
        if drift:
            date, remainder = divmod(-base, drift)
            if date > 0 and not remainder:
                return date
        return None
    if kind == 'EQ':
        return 0 if base else 1 if drift else None
    if kind == 'GT':
        return 0 if base <= 0 else (base-drift-1)//-drift if drift < 0 else None
    return 0 if base < 0 else base//-drift+1 if drift < 0 else None


def _date(clock, state, kind, limit):
    best = None
    for phase, (base, drift) in enumerate(zip(clock.bases, clock.drifts)):
        offset = clock.warm+phase
        if limit is not None and offset >= limit:
            break
        if isinstance(clock, _Polynomial):
            date = _polynomial_first(dot(base, state), dot(drift, state),
                                     dot(clock.seconds[phase], state), kind)
        elif clock.factor > 1:
            date = geometric_first(dot(base, state), dot(drift, state), clock.factor, kind)
        else:
            date = _first(dot(base, state), dot(drift, state), kind)
            if date is not None and not clock.factor and date > 1:
                date = None
        if date is None:
            continue
        date = offset+clock.period*date
        if limit is None or date < limit:
            best = limit = date
    return best


def _bad(value, kind):
    if kind == 'GT':
        return value <= 0
    if kind == 'GE':
        return value < 0
    return value != 0


@dataclass(frozen=True, slots=True)
class _Cycle:
    phases: int
    matrix: tuple
    warm: int
    period: int
    conditions: tuple
    stops: tuple
    degree: int
    terminal: bool
    last_policy: int
    policies: tuple

    @classmethod
    def cook(cls, regions, recipe, rows, shared_clocks, degree=1, terminal=False, full=False):
        forms = tuple(dict.fromkeys(tuple(row for row, _ in recipe.predicates)+recipe.readers))
        clocks = dict(zip(forms, recipe.clocks))

        def intern(row):
            return rows.setdefault(row, row)

        def read(row):
            raw = clocks[row]
            key = raw if degree == 2 else id(raw)
            if key not in shared_clocks:
                bases = tuple(map(intern, raw.bases))
                drifts = tuple(intern(row) if any(row) else () for row in raw.drifts)
                if degree == 2:
                    seconds = tuple(intern(row) if any(row) else () for row in raw.seconds)
                    shared_clocks[key] = _Polynomial(raw.warm, raw.period, bases, drifts, seconds)
                else:
                    shared_clocks[key] = Clock(raw.warm, raw.period, raw.factor, bases, drifts)
            return shared_clocks[key]

        # A valid prefix of original policies preserves nonnegativity.
        # Nonnegative GE forms cannot be its first failing condition.
        warm = recipe.warm
        conditions = tuple((intern(row) if warm else None, kind, read(row))
                           for row, kind in recipe.predicates
                           if not terminal and not (kind == 'GE' and all(v >= 0 for v in row) or
                                   kind == 'EQ' and not any(row)))
        prefix = identity(len(recipe.matrix))
        boundaries = []
        for node in recipe.nodes:
            prefix = matmul(regions[node].matrix, prefix)
            boundaries.append(tuple((intern(row) if warm else None, read(row)) for row in prefix))
        matrix = tuple(map(intern, recipe.matrix)) if warm else ()
        policies = tuple(regions[node].decisions for node in recipe.nodes) if full else ()
        return cls(len(recipe.nodes), matrix, warm, recipe.period, conditions,
                   tuple(zip(*boundaries)), degree, terminal, recipe.nodes[-1], policies)

    def window(self, state, stop, repetitions):
        """Return the first invalid repetition or STOP in a valid repetition."""
        phases = self.phases
        readers = () if stop is None else self.stops[stop]
        warm_state = state
        warm = self.warm if repetitions is None else min(repetitions, self.warm)
        for repeat in range(warm):
            if any(_bad(dot(row, warm_state), kind) for row, kind, _ in self.conditions):
                return repeat, None
            for phase, (row, _) in enumerate(readers, 1):
                if not dot(row, warm_state):
                    return repeat, repeat*phases+phase
            warm_state = matvec(self.matrix, warm_state)
        if repetitions is not None and repetitions <= warm:
            return repetitions, None

        valid = repetitions
        for _, kind, clock in self.conditions:
            date = _date(clock, state, kind, valid)
            if date is not None:
                valid = date
        stop_at = None
        for phase, (_, clock) in enumerate(readers, 1):
            date = _date(clock, state, 'STOP', valid)
            if date is not None:
                candidate = date*phases+phase
                if stop_at is None or candidate < stop_at:
                    stop_at = candidate
        return valid, stop_at

    def advance_core(self, state, count, cap=None):
        if count <= self.warm:
            for _ in range(count):
                state = matvec(self.matrix, state)
            return state
        count, phase = divmod(count-1-self.warm, self.period)
        if not count:
            return tuple(dot(readers[-1][1].bases[phase], state) for readers in self.stops)
        if self.degree == 2:
            pairs = count*(count-1)//2
            return tuple(dot(clock.bases[phase], state)+count*dot(clock.drifts[phase], state)+
                         pairs*dot(clock.seconds[phase], state)
                         for _, clock in (readers[-1] for readers in self.stops))
        if self.degree == 1:
            return tuple(dot(clock.bases[phase], state) +
                         (count if clock.factor else bool(count))*dot(clock.drifts[phase], state)
                         for _, clock in (readers[-1] for readers in self.stops))
        output = []
        for readers in self.stops:
            clock = readers[-1][1]
            base = dot(clock.bases[phase], state)
            drift = dot(clock.drifts[phase], state)
            if drift and clock.factor > 1 and cap is not None and count*clock.factor.bit_length() > cap:
                raise _OutputBudget
            output.append(base+drift*scalar_sum(clock.factor, count) if drift else base)
        return tuple(output)

    def polynomial_state(self, state):
        return all(not any(dot(row, state) for row in clock.drifts)
                   for _, clock in (readers[-1] for readers in self.stops) if clock.factor > 1)

    def terminal_date(self, state, stop):
        """A simple sink follows this cycle forever. STOP readers are nonnegative."""
        readers = self.stops[stop]
        warm_state = state
        for repeat in range(self.warm):
            for phase, (row, _) in enumerate(readers, 1):
                if not dot(row, warm_state):
                    return repeat*self.phases+phase
            warm_state = matvec(self.matrix, warm_state)
        best = None
        for phase, (_, clock) in enumerate(readers, 1):
            if clock.factor > 1:
                # A negative nonzero drift would eventually give a negative
                # actual coordinate in this invariant sink. Only k=0 can be
                # the first zero in a geometric residue.
                repeat = min((clock.warm+r for r, row in enumerate(clock.bases)
                              if not dot(row, state)), default=None)
            else:
                repeat = _date(clock, state, 'STOP', None)
            if repeat is not None:
                date = repeat*self.phases+phase
                best = date if best is None else min(best, date)
        return best


@dataclass(frozen=True, slots=True)
class _Algebraic:
    matrix: tuple
    predicates: tuple
    stops: tuple
    parameters: tuple
    last_policy: int
    policies: tuple

    degree = 0
    terminal = False
    period = 2

    @property
    def warm(self):
        return len(self.matrix)

    @property
    def phases(self):
        return len(self.stops)

    @classmethod
    def cook(cls, regions, recipe, work):
        parameters = algebra_certificate(recipe.matrix, work)
        if parameters is None:
            raise LinearUnavailable('cycle lacks an exact quadratic-root recurrence')
        prefix, stops = identity(len(recipe.matrix)), []
        for node in recipe.nodes:
            prefix = matmul(regions[node].matrix, prefix)
            stops.append(prefix)
        return cls(recipe.matrix, recipe.predicates, tuple(stops), parameters, recipe.nodes[-1],
                   tuple(regions[node].decisions for node in recipe.nodes))

    def _samples(self, state, count):
        output = [state]
        for _ in range(count):
            output.append(matvec(self.matrix, output[-1]))
        return output

    def window(self, state, stop, repetitions):
        warm = len(self.matrix)
        rows = () if stop is None else tuple(prefix[stop] for prefix in self.stops)
        values = self._samples(state, warm+5 if repetitions is None or repetitions > warm else repetitions-1)
        for k, x in enumerate(values[:warm]):
            if any(_bad(dot(row, x), relation) for row, relation in self.predicates):
                return k, None
            for phase, row in enumerate(rows, 1):
                if not dot(row, x):
                    return k, k*self.phases+phase
        if repetitions is not None and repetitions <= warm:
            return repetitions, None

        powers = [(0, 1)]

        def find(row, relation, limit):
            first = None
            for at in (warm, warm+1):
                if limit is not None and at >= limit:
                    break
                samples = tuple(dot(row, values[at+2*j]) for j in range(3))
                date = algebra_date(self.parameters, samples, relation,
                                     None if limit is None else (limit-at+1)//2, powers)
                if date is not None:
                    first = limit = at+2*date
            return first

        valid, stop_at = repetitions, None
        for row, relation in self.predicates:
            date = find(row, relation, valid)
            if date is not None:
                valid = date
        for phase, row in enumerate(rows, 1):
            date = find(row, 'STOP', valid)
            if date is not None:
                at = date*self.phases+phase
                if stop_at is None or at < stop_at:
                    stop_at = at
        return valid, stop_at

    def advance_core(self, state, count, cap=None):
        warm = len(self.matrix)
        if count < warm+2:
            return self._samples(state, count)[-1]
        start = warm+(count-warm)%2
        index = (count-start)//2
        values = self._samples(state, start+4)
        trace, product = self.parameters[:2]
        divisor = 1-trace+product
        output, powers = [], [(0, 1)]
        for a, b, c in zip(values[start], values[start+2], values[start+4]):
            constant = c-trace*b+product*a
            u, v = divisor*a-constant, divisor*b-constant
            if (u or v) and cap is not None and index*trace.bit_length() > cap:
                raise _OutputBudget
            output.append((algebra_power(index, u, v, trace, product, powers)+constant)//divisor)
        return tuple(output)

    def polynomial_state(self, state):
        values = self._samples(state, self.warm+5)
        # Two equal consecutive samples on each parity annihilate the
        # recurrence of differences, so both geometric modes are dormant.
        return all(values[k] == values[k+2] == values[k+4] for k in (self.warm, self.warm+1))


def _trie(program, width, regions, initial=None):
    nodes, root = [], 0
    for i, region in enumerate(regions):
        leaf = (compile_leaf(program, width, decisions=region.decisions) if initial is None else
                compile_leaf(program, width, decisions=region.decisions, _initial=initial))
        if leaf.matrix != region.matrix:
            raise AssertionError('linear control policy differs from its region')
        link, parent, branch, prefix = root, None, None, 0
        while link > 0:
            node = nodes[link-1]
            form, positive = leaf.predicates[prefix]
            if node[0] != form:
                raise AssertionError('inconsistent linear control partition')
            branch = 2 if positive else 1
            parent, link = node, node[branch]
            prefix += 1
        if link < 0:
            raise AssertionError('duplicate linear control policy')
        end = -i-1
        for form, positive in reversed(leaf.predicates[prefix:]):
            nodes.append([form, 0, 0])
            nodes[-1][2 if positive else 1] = end
            end = len(nodes)
        if parent is None:
            root = end
        else:
            parent[branch] = end
    return tuple((_selector(form), left, right) for form, left, right in nodes), root


def _bits(mask):
    while mask:
        low = mask & -mask
        yield low.bit_length()-1
        mask ^= low


def _extend(cone, other, matrix, pulled):
    def transform(row):
        if row not in pulled:
            pulled[row] = rowmul(row, matrix)
        return pulled[row]

    for row, strict in other.inequalities:
        cone = cone.inequality(transform(row), strict)
        if cone is None:
            return None
    for row in other.equalities:
        cone = cone.equality(transform(row))
        if cone is None:
            return None
    return cone


def _pair_graph(report, limits):
    regions, edges = report.regions, report.adjacency
    if sum(mask.bit_count() for mask in edges) > 1536:
        raise LinearUnavailable('linear history pair budget')
    pairs = tuple((i, j) for i, row in enumerate(edges) for j in _bits(row))
    ids = {pair: i for i, pair in enumerate(pairs)}
    adjacency = []
    work = _Work(limits)
    previous, pulled = -1, {}
    for i, j in pairs:
        first, second = regions[i], regions[j]
        if i != previous:
            previous, pulled = i, {}
        prefix = _extend(first.cone, second.cone, first.matrix, pulled)
        mask = 0
        if prefix is not None:
            matrix, triple = matmul(second.matrix, first.matrix), {}
            for k in _bits(edges[j]):
                cone = _extend(prefix, regions[k].cone, matrix, triple)
                # Keep inconclusive feasibility checks. An observed trace or
                # a pair of feasible edges cannot establish a triple edge.
                if cone is not None and work.feasible(cone) is not False:
                    mask |= 1 << ids[j, k]
        adjacency.append(mask)
    return pairs, tuple(adjacency)


def _triple_graph(regions, pairs, edges, limits):
    size = sum(mask.bit_count() for mask in edges)
    if size > 1536:
        raise LinearUnavailable('linear history triple budget')
    work = _Work(limits)
    work.retained_bytes = 64*size
    arcs = 0
    links = tuple(tuple(_bits(mask)) for mask in edges)
    offsets = []
    total = 0
    for outgoing in links:
        offsets.append(total)
        total += len(outgoing)
    triples, adjacency = [], []
    for (i, j), outgoing in zip(pairs, links):
        if not outgoing:
            continue
        first, second = regions[i], regions[j]
        middle = _extend(first.cone, second.cone, first.matrix, {})
        if middle is None:
            raise AssertionError('history pair contradicted during triple refinement')
        matrix = matmul(second.matrix, first.matrix)
        pulled = {}
        for q in outgoing:
            k = pairs[q][1]
            triples.append((i, j, k))
            cone = _extend(middle, regions[k].cone, matrix, pulled)
            if cone is None:
                raise AssertionError('history triple contradicted during refinement')
            product, following, mask = matmul(regions[k].matrix, matrix), {}, 0
            for offset, r in enumerate(links[q], offsets[q]):
                extended = _extend(cone, regions[pairs[r][1]].cone, product, following)
                if extended is not None and work.feasible(extended) is not False:
                    mask |= 1 << offset
                    arcs += 1
                    work.retained_bytes += 8
                    if arcs > 131072:
                        raise LinearUnavailable('linear history triple edge budget')
            adjacency.append(mask)
    return tuple(triples), tuple(adjacency)


def _history_recipes(report, limits, depth=2, graph=None):
    histories, adjacency = _pair_graph(report, limits) if graph is None else graph
    _, _, cycles, branching = graph_class(adjacency)
    if depth == 3:
        if not branching:
            raise LinearUnavailable('pair control is already flat')
        histories, adjacency = _triple_graph(report.regions, histories, adjacency, limits)
        _, _, cycles, branching = graph_class(adjacency)
    if branching:
        raise LinearUnavailable('linear history graph still branches')
    work = _Work(limits)
    count = len(report.regions)
    recipes = []
    for cycle in cycles:
        key = 0
        for region in histories[cycle[0]]:
            key = key*count+region
        recipe = _cycle(report.regions, tuple(histories[node][-1] for node in cycle), work)
        recipes.append((key, recipe, _sink(cycle, adjacency)))
    return tuple(recipes)


def _pair_recipes(report, limits):
    return _history_recipes(report, limits)


def _sink(cycle, adjacency):
    members = sum(1 << v for v in cycle)
    return all(not adjacency[v] & ~members for v in cycle)


class LinearFlatPlan:
    """All-input finite state evaluation and unlimited first-zero decisions."""

    __slots__ = ('program', 'width', 'projected', 'names', 'local', 'consumed',
                 'nodes', 'root', 'cycles', 'depth', 'policy_count', 'kind', 'stage', 'prefix')

    def __init__(self, program, width, *, depth=None, control=None, limits=None, kind=1,
                 _stage=0, _initial=None, _prefix=0, _recipes=None):
        if depth is not None and (type(depth) is not int or depth not in (1, 2, 3) or depth == 3 and _stage != 4):
            raise ValueError('invalid linear control depth')
        self.program, self.width = validate(program, width), width
        self.stage, self.prefix = _stage, _prefix
        limits = limits or ControlLimits()
        report = control or classify_control(self.program, width, limits, _initial=_initial)
        if control is not None and (report.program, report.names) != project_control(self.program):
            raise LinearUnavailable('control report belongs to a different Word')
        if _recipes is not None:
            self.depth, recipes = depth, _recipes
        elif report.flat and depth in (None, 1):
            self.depth = 1
            recipes = tuple((recipe.nodes[0], recipe, _sink(recipe.nodes, report.adjacency))
                            for recipe in report.recipes)
        elif report.label == 'CLOSED_NONFLAT' and depth != 1:
            self.depth = 2
            try:
                recipes = _pair_recipes(report, limits)
            except _Deferred as error:
                raise LinearUnavailable(str(error)) from None
        else:
            raise LinearUnavailable('linear control graph is unavailable for this depth')
        self.projected, self.names = report.program, report.names
        self.local = {v: i for i, v in enumerate(self.names)}
        self.consumed = frozenset(v for sources, _, _ in self.program for v in sources)
        self.policy_count = len(report.regions)
        if kind is None:
            kind = (3 if any(recipe.admitted and any(clock.factor > 1 for clock in recipe.clocks)
                             for _, recipe, _ in recipes) else
                    2 if not _stage or any(not recipe.admitted for _, recipe, _ in recipes) else 1)
        rows, clocks = {}, {}
        self.kind, self.cycles = kind, {}
        extended, crossing, algebra = False, False, False
        work = _Work(limits) if kind != 1 else None
        geometry = _Work(limits) if _stage == 1 else None
        for anchor, recipe, sink in recipes:
            degree, terminal = 1, False
            if not recipe.admitted:
                if kind == 1:
                    raise LinearUnavailable('cycle lacks linear readers')
                try:
                    try:
                        if _stage == 3:
                            self.cycles[anchor] = _Algebraic.cook(report.regions, recipe, work)
                            algebra = True
                            continue
                    except LinearUnavailable:
                        pass
                    recipe = _quadratic_recipe(recipe, work)
                except _Deferred as error:
                    raise LinearUnavailable(str(error)) from None
                degree = 2
                extended |= kind == 2
            elif any(clock.factor > 1 for clock in recipe.clocks):
                if kind != 3:
                    raise LinearUnavailable('geometric cycle has an uncertified exit')
                try:
                    safe = (sink or _stage == 1 and early_geometric(recipe, report.regions, geometry) or
                            _stage == 3 and fast_legacy(recipe))
                except _Deferred as error:
                    raise LinearUnavailable(str(error)) from None
                if not safe:
                    raise LinearUnavailable('geometric cycle has an uncertified exit')
                crossing |= not sink
                terminal, degree, extended = sink, 0, True
            self.cycles[anchor] = _Cycle.cook(report.regions, recipe, rows, clocks, degree,
                                              terminal, _stage in (1, 3) and degree == 0)
        if (_stage == 1 and not crossing or _stage == 3 and not algebra or
                _stage not in (1, 3) and kind != 1 and not extended):
            raise LinearUnavailable('no cycle requires the requested extension')
        self.nodes, self.root = _trie(self.projected, len(self.names), report.regions, _initial)

    @property
    def acceleration(self):
        if self.stage:
            return ('', 'geometric-crossing', 'invariant-face', 'algebraic-reader', 'history3')[self.stage]
        if self.kind == 2:
            return 'closed-quadratic' if self.depth == 1 else 'history2-quadratic'
        if self.kind == 3:
            return 'terminal-geometric'
        return 'closed-linear' if self.depth == 1 else 'history2-linear'

    @property
    def date_only(self):
        return self.kind == 3

    @property
    def node_count(self):
        return len(self.nodes)+self.policy_count+len(self.cycles)

    def _find(self, state):
        link, mask = self.root, None
        while link > 0:
            form, left, right = self.nodes[link-1]
            if type(form) is int:
                if form < 0:
                    indices = -form-1
                    positive = state[indices & 255] > state[indices >> 8]
                elif not form or not form & (form-1):
                    positive = bool(form and state[form.bit_length()-1])
                else:
                    if mask is None:
                        mask = sum(1 << i for i, value in enumerate(state) if value)
                    positive = bool(mask & form)
            else:
                positive = dot(form, state) > 0
            link = right if positive else left
        if not link:
            raise AssertionError('linear control entered an infeasible policy')
        return -link-1

    def _advance_full(self, cycle, state, count, stats):
        # Beyond warm+period, the projected coordinates are affine by
        # residue. The unread coordinates add these amounts, so their
        # successive differences are affine and the state is quadratic.
        from l0_generic import one_pass

        phases = cycle.phases
        start = min(count, cycle.warm+cycle.period)
        strides, tail = divmod(count-start, cycle.period)
        short = list(state)
        for _ in range((start+tail)*phases):
            one_pass(self.program, short)
        if cycle.degree == 2:
            samples = [tuple(short)]
            for _ in range(min(strides, 3)):
                for _ in range(cycle.period*phases):
                    one_pass(self.program, short)
                samples.append(tuple(short))
            if strides > 3:
                pairs = strides*(strides-1)//2
                triples = pairs*(strides-2)//3
                short = tuple(a+strides*(b-a)+pairs*(c-2*b+a)+triples*(d-3*c+3*b-a)
                              for a, b, c, d in zip(*samples))
            evaluated = (start+tail+min(strides, 3)*cycle.period)*phases
            stats['literal_passes'] += evaluated
            stats['jumped_passes'] += count*phases-evaluated
            return tuple(short)
        if strides:
            initial = tuple(short)
            for _ in range(cycle.period*phases):
                one_pass(self.program, short)
            if strides > 1:
                following = tuple(short)
                for _ in range(cycle.period*phases):
                    one_pass(self.program, short)
                if strides > 2:
                    pairs = strides*(strides-1)//2
                    short = tuple(a+strides*(b-a)+pairs*(c-2*b+a)
                                  for a, b, c in zip(initial, following, short))
        evaluated = (start+tail+min(strides, 2)*cycle.period)*phases
        stats['literal_passes'] += evaluated
        stats['jumped_passes'] += count*phases-evaluated
        return tuple(short)

    def _advance_growing(self, cycle, state, count):
        matrix = identity(self.width)
        for policy in cycle.policies:
            leaf = compile_leaf(self.program, self.width, decisions=policy)
            matrix = matmul(leaf.matrix, matrix)
        return power_apply(matrix, count, state)

    def _execute(self, state, horizon, stop, full, cap=None, previous=None):
        from l0_generic import one_pass

        program = self.program if full else self.projected
        project = full and len(self.names) < self.width
        local_stop = self.local.get(stop) if full else stop
        seeded = previous is not None
        at, previous, earlier = 0, previous if seeded else -1, -1
        history = self.depth > 1
        stats = dict(literal_passes=0, jumped_passes=0, linear_cycles=0, linear_depth=self.depth)
        while horizon is None or at < horizon:
            core = tuple(state[v] for v in self.names) if project else state
            first = not at and not seeded
            node, cycle = -1, None
            if not first:
                node = self._find(core)
                if self.depth < 3 or earlier >= 0:
                    key = node if not history else previous*self.policy_count+node
                    if self.depth == 3:
                        key += earlier*self.policy_count**2
                    cycle = self.cycles.get(key)
            if cycle is not None:
                phases = cycle.phases
                remaining = None if horizon is None else horizon-at
                if cycle.terminal and not full:
                    date = cycle.terminal_date(core, local_stop)
                    if date is None:
                        return 'NEVER', at, state, stats
                    if remaining is not None and date > remaining:
                        return 'UP_TO', horizon, state, stats
                    stats['jumped_passes'] += date
                    return 'FOUND', at+date, state, stats
                if remaining is None or remaining >= phases:
                    valid, stop_at = cycle.window(core, local_stop, None if remaining is None else remaining//phases)
                    if stop_at is not None and not full:
                        stats['jumped_passes'] += stop_at
                        return 'FOUND', at+stop_at, state, stats
                    if stop_at is None and valid is None:
                        return 'NEVER', at, state, stats
                    count = valid if stop_at is None else (stop_at-1)//phases
                    if count:
                        stats['linear_cycles'] += 1
                        if project and cycle.degree == 0:
                            if (cycle.policies and self.width <= 16 and
                                    count*(1+2*len(self.program)*phases) <= cap):
                                state = self._advance_growing(cycle, state, count)
                                stats['jumped_passes'] += count*phases
                            elif cycle.polynomial_state(core):
                                state = self._advance_full(cycle, state, count, stats)
                            else:
                                raise _OutputBudget
                        elif project:
                            state = self._advance_full(cycle, state, count, stats)
                        else:
                            state = cycle.advance_core(state, count, cap)
                            stats['jumped_passes'] += count*phases
                        at += count*phases
                        if at == horizon:
                            break
                        if history:
                            core = tuple(state[v] for v in self.names) if project else state
                            node = self._find(core)
                            previous = cycle.last_policy
            next_state = list(state)
            acted = one_pass(program, next_state)
            following = tuple(next_state)
            at += 1
            stats['literal_passes'] += 1
            if stop is not None and not next_state[stop]:
                return 'FOUND', at, following, stats
            if not acted or following == state:
                if horizon is None:
                    return 'NEVER', at, state, stats
                stats['jumped_passes'] += horizon-at
                return 'NEVER' if stop is not None else 'UP_TO', horizon, state, stats
            state = following
            if history:
                earlier, previous = previous, self._find(core) if first else node
        return 'UP_TO', at, state, stats

    def _input(self, values, horizon, stop):
        from l0_flat import _natural

        if not (type(values) is tuple and all(type(value) is int and value >= 0 for value in values)):
            values = tuple(_natural(v, 'value') for v in values)
        if len(values) != self.width:
            raise ValueError('L0 input width mismatch')
        if horizon is not None:
            horizon = _natural(horizon, 'horizon')
        if stop is not None:
            stop = _natural(stop, 'termination variable')
            if stop >= self.width:
                raise ValueError('invalid termination variable')
        return values, horizon, stop

    def _front(self, values, horizon, stop):
        from l0_generic import one_pass

        count = self.prefix if horizon is None else min(horizon, self.prefix)
        if not count:
            return values, 0, False
        following = list(values)
        for at in range(1, count+1):
            one_pass(self.program, following)
            if stop is not None and not following[stop]:
                return tuple(following), at, True
        return tuple(following), count, False

    def _short_full(self, values, horizon, stop):
        from l0_generic import Result, one_pass

        # Unread variables only accumulate. Repeating all source and guard
        # values repeats each pass and adds the same drift to observers.
        project = len(self.names) < self.width
        states = [values]
        keys = [tuple(map(values.__getitem__, self.names)) if project else values]
        state = list(values)
        for at in range(1, 4):
            one_pass(self.program, state)
            following = tuple(state)
            if stop is not None and not state[stop]:
                return Result(following, at, at, 'FOUND', {'literal_passes': at}), None, None
            key = tuple(map(state.__getitem__, self.names)) if project else following
            if key in keys:
                start = keys.index(key)
                repeats, tail = divmod(horizon-start, at-start)
                output = states[start+tail]
                if project:
                    output = tuple(a+repeats*(b-c) for a, b, c in zip(output, following, states[start]))
                stats = dict(literal_passes=at, jumped_passes=horizon-at,
                             linear_depth=self.depth, linear_short_cycles=1)
                return Result(output, horizon, None, 'NEVER' if stop is not None else 'UP_TO', stats), None, None
            keys.append(key)
            states.append(following)
        return None, following, self._find(keys[-2]) if self.depth == 2 else -1

    def _full(self, values, horizon, stop, cap):
        from l0_generic import Result

        if horizon is None:
            raise ValueError('full L0 evaluation requires a finite horizon')
        values, horizon, stop = self._input(values, horizon, stop)
        if stop is not None and not values[stop]:
            return Result(values, 0, 0, 'FOUND', {})
        values, elapsed, found = self._front(values, horizon, stop)
        if found:
            return Result(values, elapsed, elapsed, 'FOUND', {'literal_passes': elapsed})
        previous = None
        if self.stage == 1 and 64 <= horizon <= 4096:
            short, values, previous = self._short_full(values, horizon, stop)
            if short is not None:
                return short
            elapsed += 3
        status, date, state, stats = self._execute(values, horizon-elapsed, stop, True, cap, previous)
        date += elapsed
        stats['literal_passes'] += elapsed
        return Result(state, date, date if status == 'FOUND' else None, status, stats)

    def run(self, values, horizon, stop=None):
        if self.date_only:
            raise ValueError('extended geometric plan only guarantees first zero')
        return self._full(values, horizon, stop, None)

    def try_full(self, values, horizon, stop=None):
        if not self.date_only:
            return self.run(values, horizon, stop)
        if self.stage not in (1, 3):
            return None
        try:
            return self._full(values, horizon, stop, 1 << 20)
        except _OutputBudget:
            return None

    def _zero(self, values, horizon, stop):
        from l0_generic import Zero

        values, horizon, stop = self._input(values, horizon, stop)
        if stop is None:
            raise ValueError('a termination variable is required')
        if not values[stop]:
            return Zero('FOUND', 0, 'initial-zero', {})
        if stop not in self.consumed:
            return Zero('NEVER', 0, 'nonconsumed-positive', {})
        if horizon == 0:
            return Zero('UP_TO', 0, None, {})
        values, elapsed, found = self._front(values, horizon, stop)
        if found:
            return Zero('FOUND', elapsed, self.acceleration, {'literal_passes': elapsed})
        state = tuple(values[v] for v in self.names)
        status, date, _, stats = self._execute(state, None if horizon is None else horizon-elapsed,
                                               self.local[stop], False)
        stats['literal_passes'] += elapsed
        return Zero(status, date+elapsed, None if status == 'UP_TO' else self.acceleration, stats)

    def run_bounded(self, values, horizon, stop):
        if horizon is None:
            raise ValueError('bounded L0 decision requires a finite horizon')
        return self._zero(values, horizon, stop)

    def first_zero_global(self, values, stop):
        return self._zero(values, None, stop)


def cook_next(program, width, stage=0, *, depth=None, control=None, limits=None):
    """Cook one extension, or take the first available in census order."""
    if type(stage) is not int or not 0 <= stage <= 4:
        raise ValueError('invalid L0 extension stage')
    if depth is not None and (type(depth) is not int or depth not in (1, 2, 3)):
        raise ValueError('invalid L0 extension depth')
    program = validate(program, width)
    limits = limits or ControlLimits()
    projected, names = project_control(program)
    if control is not None and (control.program, control.names) != (projected, names):
        raise LinearUnavailable('control report belongs to a different Word')
    report, graph, recipes = control, None, None
    unflat = False
    last = 'no extended control proof'

    def pair_graph():
        nonlocal graph
        if graph is None:
            try:
                graph = _pair_graph(report, limits)
            except (LinearUnavailable, _Deferred) as error:
                graph = str(error)
        if isinstance(graph, str):
            raise LinearUnavailable(graph)
        return graph

    for current in (stage,) if stage else (1, 2, 3, 4):
        try:
            if current == 2:
                if depth == 3:
                    raise LinearUnavailable('invariant faces use at most two policies')
                if (len(program)+width)**2 > limits.cells:
                    raise LinearUnavailable('invariant face cell budget')
                basis = identity(len(names))
                for prefix, representatives in invariant_faces(program, width):
                    selected = {}
                    indices = tuple(-1 if representatives[v] < 0 else selected.setdefault(representatives[v], i)
                                    for i, v in enumerate(names))
                    if indices == tuple(range(len(names))):
                        continue
                    initial = tuple((0,)*len(names) if i < 0 else basis[i] for i in indices)
                    try:
                        return LinearFlatPlan(program, width, depth=depth, limits=limits, kind=None,
                                              _stage=2, _initial=initial, _prefix=prefix)
                    except LinearUnavailable:
                        continue
                raise LinearUnavailable('no admissible invariant face')
            if report is None:
                report = classify_control(program, width, limits)
            if current == 4:
                if depth not in (None, 3) or report.label != 'CLOSED_NONFLAT':
                    raise LinearUnavailable('control unavailable for history of three')
                selected_depth = 3
                selected_recipes = _history_recipes(report, limits, 3, pair_graph())
                kind = None
            else:
                selected_depth = 1 if report.flat else 2
                if (depth not in (None, selected_depth) or not report.closed or unflat):
                    raise LinearUnavailable('control unavailable for extended readers')
                if recipes is None:
                    if report.flat:
                        recipes = tuple((recipe.nodes[0], recipe, _sink(recipe.nodes, report.adjacency))
                                        for recipe in report.recipes)
                    else:
                        try:
                            recipes = _history_recipes(report, limits, graph=pair_graph())
                        except LinearUnavailable:
                            unflat = True
                            raise
                selected_recipes, kind = recipes, 3
            return LinearFlatPlan(program, width, depth=selected_depth, control=report, limits=limits,
                                  kind=kind, _stage=current, _recipes=selected_recipes)
        except (LinearUnavailable, _Deferred) as error:
            last = str(error)
    raise LinearUnavailable(last)
