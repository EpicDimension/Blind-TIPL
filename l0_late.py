"""Exact first-zero queries after a geometric calendar exits its policy."""

from dataclasses import dataclass

from d0_small_power import CONSOLE_BITS, _INTEGER_BITS, numeric_budget
from l0_affine_geometric import AffineGeometricClock
from l0_clocks import Clock, certify, dot, identity, matmul, rowmul
from l0_words import compile_leaf


class Declined(Exception):
    pass


class _Power:
    __slots__ = ('gain', 'exponent', 'value')

    def __init__(self, gain, exponent):
        self.gain, self.exponent, self.value = gain, exponent, None

    def sign(self, pair):
        a, b = pair
        if not a or not b or (a > 0) == (b > 0):
            value = a or b
            return (value > 0)-(value < 0)
        lower = self.exponent*(self.gain.bit_length()-1)
        if lower+b.bit_length() > a.bit_length() or lower >= (abs(a)//abs(b)).bit_length():
            return 1 if b > 0 else -1
        # In this case the power is at most twice the bit length of a.
        if self.value is None:
            self.value = pow(self.gain, self.exponent)
        value = a+b*self.value
        return (value > 0)-(value < 0)


def _project(row, state):
    a = b = 0
    for coefficient, (constant, geometric) in zip(row, state):
        if coefficient:
            a += coefficient*constant
            b += coefficient*geometric
    return a, b


@dataclass(frozen=True, slots=True)
class _Term:
    scale: _Power
    pair: tuple

    def __rmul__(self, factor):
        return _Term(self.scale, (factor*self.pair[0], factor*self.pair[1]))

    def __add__(self, other):
        return _Term(self.scale, (self.pair[0]+other.pair[0], self.pair[1]+other.pair[1]))

    def __bool__(self):
        return self.scale.sign(self.pair) != 0

    def __gt__(self, other):
        if other == 0:
            return self.scale.sign(self.pair) > 0
        if isinstance(other, _Term):
            return self.scale.sign((self.pair[0]-other.pair[0], self.pair[1]-other.pair[1])) > 0
        return NotImplemented


def boundary(cycle, values, count):
    """Return a common power and scaled coordinates at the exact exit."""
    exponent, residue = divmod(count-1-cycle.warm, cycle.period)
    if exponent < 256:
        return None
    clocks = tuple(readers[-1][1] for readers in cycle.stops)
    if isinstance(clocks[0], AffineGeometricClock):
        terms = tuple((dot(clock.bases[residue], values)+exponent*dot(clock.drifts[residue], values),
                       dot(clock.seconds[residue], values)) for clock in clocks)
        return _Power(clocks[0].factor, exponent), terms
    rows = tuple((clock.factor, dot(clock.bases[residue], values), dot(clock.drifts[residue], values))
                 for clock in clocks)
    gains = {gain for gain, _, drift in rows if gain > 1 and drift}
    if len(gains) > 1:
        raise Declined
    gain = next(iter(gains), 2)
    divisor = gain-1
    return _Power(gain, exponent), tuple((a*divisor-b, b) if g > 1 and b else
                                         ((a+b*(exponent if g == 1 else 1))*divisor, 0)
                                         for g, a, b in rows)


def _pass(rows, scale, state):
    following = list(state)
    for sources, guards, targets in rows:
        if any(not scale.sign(following[guard]) for guard in guards):
            continue
        a, b = following[sources[0]]
        if len(sources) == 2:
            c, d = following[sources[1]]
            if scale.sign((a-c, b-d)) > 0:
                a, b = c, d
        for source in sources:
            c, d = following[source]
            following[source] = c-a, d-b
        for target in targets:
            c, d = following[target]
            following[target] = c+a, d+b
    return tuple(following)


def _warms(clock, form, matrix, scale, state):
    for _ in range(clock.warm):
        yield scale.sign(_project(form, state))
        form = rowmul(form, matrix)


def _clock_zero(clock, form, matrix, scale, state):
    for repeat, sign in enumerate(_warms(clock, form, matrix, scale, state)):
        if not sign:
            return repeat
    best = None
    for residue, (base, drift) in enumerate(zip(clock.bases, clock.drifts)):
        a, b = _project(base, state)
        c, d = _project(drift, state)
        repeat = clock.warm+residue
        if not scale.sign((a, b)):
            pass
        elif not clock.factor:
            if scale.sign((a+c, b+d)):
                continue
            repeat += clock.period
        elif scale.sign((c, d)) >= 0:
            continue
        else:
            raise Declined
        best = repeat if best is None else min(best, repeat)
    return best


def _period(rows, scale, state, stop, phases, budget):
    matrix = identity(len(state))
    predicates, outputs = {}, []
    after = state
    for _ in range(phases):
        leaf = compile_leaf(rows, len(state), values=tuple(_Term(scale, term) for term in after))
        predicates.update((rowmul(form, matrix), positive) for form, positive in leaf.predicates)
        matrix = matmul(leaf.matrix, matrix)
        if any(value.bit_length() > 256 for row in matrix for value in row):
            raise Declined
        after = tuple(_project(row, state) for row in matrix)
        outputs.append(matrix[stop])
    clocks = {}
    for form in dict.fromkeys((*predicates, *outputs)):
        budget[0] -= len(state)**2
        if budget[0] < 0:
            raise Declined
        clock = certify(matrix, form, max_bits=256)
        if clock is None:
            raise Declined
        clocks[form] = clock
    for form, positive in predicates.items():
        clock = clocks[form]
        if any((sign > 0) != positive for sign in _warms(clock, form, matrix, scale, state)):
            raise Declined
        for base, drift in zip(clock.bases, clock.drifts):
            a, b = _project(base, state)
            c, d = _project(drift, state)
            if (scale.sign((a, b)) > 0) != positive:
                raise Declined
            if not clock.factor:
                if (scale.sign((a+c, b+d)) > 0) != positive:
                    raise Declined
            elif scale.sign((c, d))*(1 if positive else -1) < 0:
                raise Declined
    best = None
    for phase, form in enumerate(outputs, 1):
        repeat = _clock_zero(clocks[form], form, matrix, scale, state)
        if repeat is not None:
            date = phases*repeat+phase
            best = date if best is None else min(best, date)
    return best


def _answer(date, horizon, elapsed):
    if date is None:
        return 'NEVER', elapsed
    return ('UP_TO', horizon) if horizon is not None and date > horizon else ('FOUND', date)


def suffix(rows, scale, state, horizon, stop):
    """Prove a recurrent original-PC policy or leave the caller at its old boundary."""
    if len(state) > 16 or len(rows) > 32:
        raise Declined
    checkpoint, power, age = None, 1, 0
    budget = [1 << 17]
    for elapsed in range(257):
        if not scale.sign(state[stop]):
            return 'FOUND', elapsed, elapsed
        if state == checkpoint:
            return 'NEVER', elapsed, elapsed
        if elapsed == horizon:
            return 'UP_TO', elapsed, elapsed
        if elapsed <= 4 or not elapsed & (elapsed-1):
            for phases in range(1, 5):
                try:
                    date = _period(rows, scale, state, stop, phases, budget)
                except Declined:
                    continue
                status, steps = _answer(None if date is None else elapsed+date, horizon, elapsed)
                return status, steps, elapsed
        if not elapsed or age == power:
            checkpoint = state
            if elapsed:
                power *= 2
            age = 0
        state = _pass(rows, scale, state)
        age += 1
    raise Declined


def _key(history, count):
    key = 0
    for policy in history:
        key = key*count+policy
    return key


def _terminal(cycle, scale, state, stop):
    warm_state = state
    for repeat in range(cycle.warm):
        for phase, (form, _) in enumerate(cycle.stops[stop], 1):
            if not scale.sign(_project(form, warm_state)):
                return repeat*cycle.phases+phase
        warm_state = tuple(_project(row, warm_state) for row in cycle.matrix)
    best = None
    for phase, (_, clock) in enumerate(cycle.stops[stop], 1):
        for residue, (base, drift) in enumerate(zip(clock.bases, clock.drifts)):
            a, b = _project(base, state)
            repeat = clock.warm+residue
            if scale.sign((a, b)):
                # For a terminal cycle the true coordinate stays nonnegative.
                # A negative drift is therefore possible only at factor zero.
                if clock.factor:
                    continue
                c, d = _project(drift, state)
                if scale.sign((a+c, b+d)):
                    continue
                repeat += clock.period
            date = repeat*cycle.phases+phase
            best = date if best is None else min(best, date)
    return best


def _terminal_after_exit(graph, cycle_by_node, terminals, exits):
    from l0_linear import _bits

    seen = set()
    while exits:
        node = exits.pop()
        if node in seen:
            continue
        seen.add(node)
        if node in cycle_by_node:
            if cycle_by_node[node] not in terminals:
                return False
        else:
            exits.extend(_bits(graph[node]))
    return True


class Calendar:
    __slots__ = ('plan', 'late', 'policies', 'terminals', 'nodes', 'kind')

    def __init__(self, plan, late, policies, terminals, nodes, universal):
        self.plan, self.late, self.policies = plan, frozenset(late), policies
        self.terminals, self.nodes = frozenset(terminals), nodes
        self.kind = 3 if universal else 1

    def _symbolic_tail(self, scale, state, horizon, stop, history):
        plan = self.plan
        if self.kind != 3:
            return suffix(plan.projected, scale, state, horizon, stop)
        for elapsed in range(self.nodes+plan.depth+1):
            if not scale.sign(state[stop]):
                return 'FOUND', elapsed, elapsed
            if elapsed == horizon:
                return 'UP_TO', elapsed, elapsed
            node = plan._find(tuple(_Term(scale, value) for value in state))
            if len(history) == plan.depth-1:
                key = _key((*history, node), plan.policy_count)
                if key in self.terminals:
                    date = _terminal(plan.cycles[key], scale, state, stop)
                    status, steps = _answer(None if date is None else elapsed+date, horizon, elapsed)
                    return status, steps, elapsed
            if plan.depth > 1:
                history = (*history, node)[1-plan.depth:]
            state = _pass(plan.projected, scale, state)
        raise Declined

    def dates(self, values, horizon, stop):
        cap = _INTEGER_BITS.get() or CONSOLE_BITS
        with numeric_budget(0):
            return self._dates(values, horizon, stop, cap)

    def _dates(self, values, horizon, stop, cap):
        from l0_generic import Zero, one_pass
        from l0_linear import _Cycle, _OutputBudget

        plan = self.plan
        if not values[stop]:
            return Zero('FOUND', 0, 'initial-zero', {})
        if stop not in plan.consumed:
            return Zero('NEVER', 0, 'nonconsumed-positive', {})
        state = tuple(values[v] for v in plan.names)
        stop = plan.local[stop]
        at = literal = 0
        history = ()

        def result(status, steps):
            if status == 'NEVER' and horizon is not None:
                steps = horizon
            return Zero(status, steps, 'late-geometric' if status != 'UP_TO' else None,
                        dict(literal_passes=literal, jumped_passes=max(0, steps-literal), late_calendar=1))

        try:
            # An exact flat history cannot visit a cycle twice once it exits.
            for _ in range(2*self.nodes+plan.depth+1):
                if at == horizon:
                    return result('UP_TO', at)
                node = plan._find(state)
                key = _key((*history, node), plan.policy_count)
                cycle = plan.cycles.get(key) if len(history) == plan.depth-1 else None
                if cycle is not None:
                    remaining = None if horizon is None else horizon-at
                    phases = cycle.phases
                    if (cycle.terminal or key in self.terminals) and isinstance(cycle, _Cycle):
                        date = cycle.terminal_date(state, stop)
                        status, date = _answer(None if date is None else at+date, horizon, at)
                        return result(status, date)
                    repetitions = None if remaining is None else (remaining+phases-1)//phases
                    valid, date = cycle.window(state, stop, repetitions)
                    if date is not None:
                        return result('FOUND', at+date) if horizon is None or at+date <= horizon else result('UP_TO', horizon)
                    if valid is None:
                        return result('NEVER', at if horizon is None else horizon)
                    if repetitions is not None and valid >= repetitions:
                        return result('UP_TO', horizon)
                    if valid:
                        following = self.policies[key]
                        if plan.depth > 1:
                            repeats = min(valid, (plan.depth+phases-2)//phases)
                            history = (*history, *(following*repeats))[1-plan.depth:]
                        if key in self.late and (terms := boundary(cycle, state, valid)) is not None:
                            at += valid*phases
                            left = None if horizon is None else horizon-at
                            status, steps, used = self._symbolic_tail(*terms, left, stop, history)
                            literal += used
                            return result(status, at+steps)
                        # Reuse the width of the exact prefix without allowing
                        # the optional jump to increase it beyond the cap.
                        boundary_cap = max(cap, max(map(int.bit_length, state), default=0))
                        state = cycle.advance_core(state, valid, boundary_cap, strict=False)
                        at += valid*phases
                        node = plan._find(state)
                x = list(state)
                one_pass(plan.projected, x)
                at += 1
                literal += 1
                if not x[stop]:
                    return result('FOUND', at)
                following = tuple(x)
                if following == state:
                    return result('NEVER', at if horizon is None else horizon)
                state = following
                if plan.depth > 1:
                    history = (*history, node)[1-plan.depth:]
        except (Declined, _OutputBudget):
            pass
        return None


def cook(program, width, *, control=None, scratch=None):
    from l0_classify import ControlLimits, _Deferred, _cycle, classify_control, graph_class
    from l0_linear import LinearFlatPlan, LinearUnavailable, _bits, _pair_graph, _sink, _triple_graph, _Work

    limits = ControlLimits()
    report = control if control is not None else classify_control(program, width, limits)
    if not report.closed:
        raise LinearUnavailable('late dates require closed control')
    try:
        depth = 1
        histories = tuple((i,) for i in range(len(report.regions)))
        graph = report.adjacency
        shape = None
        if not report.flat:
            depth = 2
            pair = _pair_graph(report, limits) if scratch is None else scratch.graph(report, limits)
            histories, graph = pair
            shape = graph_class(graph) if scratch is None else scratch.classify(pair)
            if shape[-1]:
                depth = 3
                triple = (_triple_graph(report.regions, histories, graph, limits) if scratch is None else
                          scratch.triples(report, limits, pair))
                histories, graph = triple
                shape = graph_class(graph) if scratch is None else scratch.classify(triple)
        _, _, cycles, branching = shape or graph_class(graph)
        if branching:
            raise LinearUnavailable('late date history still branches')
        if not any(not _sink(nodes, graph) for nodes in cycles):
            raise LinearUnavailable('no nonterminal cycle')
        count = len(report.regions)
        work = _Work(limits)
        recipes = tuple((_key(histories[nodes[0]], count),
                         _cycle(report.regions, tuple(histories[node][-1] for node in nodes), work),
                         _sink(nodes, graph)) for nodes in cycles)
        late = set()
        plan = LinearFlatPlan(program, width, depth=depth, control=report, limits=limits, kind=3,
                              _stage=5, _recipes=recipes, _composed=True, _late=late)
    except _Deferred as error:
        raise LinearUnavailable(str(error)) from None
    if not late:
        raise LinearUnavailable('no late exit')

    from l0_linear import _Cycle
    sinks = {key for key, _, sink in recipes if sink}
    terminals = {key for key, cycle in plan.cycles.items()
                 if isinstance(cycle, _Cycle) and key in sinks and
                 all(isinstance(clock, Clock) for readers in cycle.stops for _, clock in readers)}
    universal = all(isinstance(cycle, _Cycle) for cycle in plan.cycles.values())
    symbolic = {key for key, cycle in plan.cycles.items()
                if isinstance(cycle, _Cycle) and key not in sinks and not cycle.degree}
    cycle_by_node = {node: key for nodes, (key, _, _) in zip(cycles, recipes) for node in nodes}
    exits = []
    for nodes, (key, _, _) in zip(cycles, recipes):
        if key not in symbolic:
            continue
        cycle = plan.cycles[key]
        clocks = tuple(readers[-1][1] for readers in cycle.stops)
        gains = {clock.factor for clock in clocks if clock.factor > 1 and any(map(any,
                 clock.seconds if isinstance(clock, AffineGeometricClock) else clock.drifts))}
        universal &= len(gains) <= 1
        exits.extend(v for node in nodes for v in _bits(graph[node]) if v not in nodes)
    universal = universal and _terminal_after_exit(graph, cycle_by_node, terminals, exits)
    return Calendar(plan, symbolic if universal else late,
                    {key:recipe.nodes for key, recipe, _ in recipes}, terminals, len(graph), universal)
