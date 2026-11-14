"""Monotone source differences, using the shared positive D0/debit engine.

Only immutable incidence certificates and positive operators are shared. Gaps,
finite budgets and saturation bounds always belong to the numeric query.
"""
from dataclasses import dataclass
from d0_guarded import _add
from resources import ResourcePlan, Edge, get_operator, _profile
from nonrenewable import _mask


@dataclass(frozen=True, slots=True)
class Spec:
    pairs: tuple
    resources: tuple
    weights: tuple
    lower_weights: tuple
    unary: bool = False

    def snapshot(self):
        return 1, self.pairs, self.resources, self.weights, self.lower_weights, int(self.unary)


def _weights(rows, charged, width):
    if not any(charged):
        return (0,)*width
    needed = {v for row, charge in zip(rows, charged) if charge for v in row[0]}
    predecessors = [[] for _ in range(width)]
    for sources, _, targets in rows:
        for v in targets:
            predecessors[v].extend(sources)
    pending = list(needed)
    for v in pending:
        for source in predecessors[v]:
            if source not in needed:
                needed.add(source)
                pending.append(source)
    successors = {v: set() for v in needed}
    uses = {v: [] for v in needed}
    for (sources, _, targets), charge in zip(rows, charged):
        following = tuple(t for t in targets if t in needed)
        for source in sources:
            if source in needed:
                uses[source].append((following, charge))
                successors[source].update(following)
    parents = {v: [] for v in needed}
    for source, targets in successors.items():
        for v in targets:
            parents[v].append(source)
    remaining = {v: len(s) for v, s in successors.items()}
    pending = [v for v, degree in remaining.items() if not degree]
    result = [0]*width
    for v in pending:
        result[v] = max(1, max((sum(result[t] for t in ts)+c for ts, c in uses[v]), default=0))
        for source in parents[v]:
            remaining[source] -= 1
            if not remaining[source]:
                pending.append(source)
    if len(pending) != len(needed):
        raise ValueError('cyclic finite exception budget')
    return tuple(result)


def recognition(program, width, finite=None):
    from finite_delta import closure
    finite = frozenset(closure(program) if finite is None else finite)
    consumers, producers, delta_partners = [[] for _ in range(width)], [set() for _ in range(width)], [set() for _ in range(width)]
    for pc, (sources, _, targets) in enumerate(program):
        for v in sources:
            consumers[v].append(pc)
        for v in targets:
            producers[v].add(pc)
        if len(sources) == 2:
            a, b = sources
            delta_partners[a].add(b)
            delta_partners[b].add(a)

    def choose(unary):
        pairs = []
        for a in range(width):
            if len(delta_partners[a]) != 1:
                continue
            b = next(iter(delta_partners[a]))
            if b <= a or delta_partners[b] != {a}:
                continue
            for upper, lower in ((a, b), (b, a)):
                cu = consumers[upper]
                if any(len(program[pc][0]) != 2 for pc in cu):
                    continue
                if not unary and cu != consumers[lower]:
                    continue
                exceptions = producers[lower]-producers[upper]
                if exceptions and (unary or not exceptions <= finite):
                    continue
                pairs.append((upper, lower))
                break
        if not pairs:
            return None
        partners = {v: u for u, v in pairs}
        reps = tuple(v for v in range(width) if v not in partners)
        inverse = {v: i for i, v in enumerate(reps)}
        mapping = tuple(inverse[partners.get(v, v)] for v in range(width))
        projected = tuple(tuple(tuple(sorted({mapping[v] for v in role})) for role in row) for row in program)
        if unary:
            paired = {frozenset(pair) for pair in pairs}
            if any(frozenset(sources) not in paired for sources, _, _ in program if len(sources) == 2):
                return None
            return Spec(tuple(pairs), (), (0,)*width, (0,)*width, True)
        try:
            reserves, weights = _profile(projected, len(reps))
            charge = tuple(sum(lower in targets and upper not in targets for upper, lower in pairs)
                           for _, _, targets in program)
            lower_weights = _weights(projected, charge, len(reps))
        except ValueError:
            return None
        result_w, result_l = [0]*width, [0]*width
        for v, w, l in zip(reps, weights, lower_weights):
            result_w[v], result_l[v] = w, l
        return Spec(tuple(pairs), tuple(reps[v] for v in reserves), tuple(result_w), tuple(result_l))

    return choose(False) or choose(True)


spec = recognition


class Phase(ResourcePlan):
    """A fixed sign/resource face; reuse existing routes, blocks and powers."""
    __slots__ = ('owner', 'mode', 'active', 'lookup')

    def __init__(self, owner, mode, active):
        self.owner, self.word, self.mode, self.active = owner, owner.word, mode, active
        self.resources = owner.resources
        self.edges, self.blocks, self._routes = {}, {}, {}
        self._identity_rows = None
        self.lookup = owner.lookup

    def positive(self, v, mask):
        pair = self.lookup.get(v)
        if pair is not None:
            i, upper = pair
            if self.mode[i] > 0 and upper or self.mode[i] < 0 and not upper:
                return True
            return bool(mask >> self.owner.spec.pairs[i][0] & 1)
        if v in self.owner.rindex:
            return bool(self.active >> self.owner.rindex[v] & 1)
        return bool(mask >> v & 1)

    def _edge(self, active, mask):
        key = active, mask
        known = self.edges.get(key)
        if known is not None:
            return known
        n, spec = self.word.width, self.owner.spec
        rows = [((i, 1),) for i in range(n)]
        debits = [() for _ in self.resources]
        barrier = None
        for pc, (sources, guards, targets) in enumerate(self.word.program):
            if not all(self.positive(v, mask) for v in guards):
                continue
            source_pair = self.lookup.get(sources[0])
            lower_unary = len(sources) == 1 and source_pair is not None
            if lower_unary and self.mode[source_pair[0]] < 0:
                barrier = pc
                break
            if not all(self.positive(v, mask) for v in sources):
                continue
            reserve = tuple(self.owner.rindex[v] for v in sources if v in self.owner.rindex)
            if (len(sources) == 1 and reserve or len(reserve) == 2 or
                    any(v in self.owner.rindex for v in targets)):
                barrier = pc
                break
            if source_pair is not None:
                i = source_pair[0]
                source = spec.pairs[i][0]
                if lower_unary and self.mode[i] == 0:
                    barrier = pc
                    break
            elif len(sources) == 2:
                source = next(v for v in sources if v not in self.owner.rindex)
            else:
                source = sources[0]
            touched = {}
            for target in targets:
                pair = self.lookup.get(target)
                if pair is not None:
                    touched[pair[0]] = touched.get(pair[0], 0) | (1 if pair[1] else 2)
            if any(bits == 2 or bits == 1 and self.mode[i] == 0 for i, bits in touched.items()):
                barrier = pc
                break
            amount = rows[source]
            rows[source] = ()
            mask &= ~(1 << source)
            if lower_unary:
                i = source_pair[0]
                h = spec.pairs[i][1]
                rows[h] = _add(rows[h], amount)
                mask |= 1 << h
            if len(sources) == 2 and source_pair is None:
                for ri in reserve:
                    at = len(spec.pairs)+ri
                    debits[at] = _add(debits[at], amount)
            for target in targets:
                if target in self.lookup:
                    continue
                rows[target] = _add(rows[target], amount)
                mask |= 1 << target
            for i, bits in touched.items():
                u, v = spec.pairs[i]
                if bits == 3:
                    rows[u] = _add(rows[u], amount)
                    mask |= 1 << u
                elif self.mode[i] < 0:
                    rows[u] = _add(rows[u], amount)
                    debits[i] = _add(debits[i], amount)
                    mask |= 1 << u
                else:
                    rows[v] = _add(rows[v], amount)
                    mask |= 1 << v
        zero, dense = (0,)*n, []
        for row in rows:
            if not row:
                dense.append(zero)
                continue
            result = list(zero)
            for j, c in row:
                result[j] = c
            dense.append(tuple(result))
        operator = get_operator(self.word.pool, self.word.pool._matrix(tuple(dense)), tuple(debits))
        result = self.edges[key] = Edge(mask, barrier, operator)
        if (journal := self.owner._journal()) is not None:
            journal.extension(self.word, owned=88+result.__sizeof__())
        return result

    def _record_block(self, _key):
        if (journal := self.owner._journal()) is not None:
            journal.extension(self.word, owned=112)


class Plan:
    __slots__ = ('word', 'spec', 'lookup', 'rindex', 'phases', 'resources', '_consumed')

    def __init__(self, word, certificate):
        self.word, self.spec, self.phases = word, certificate, {}
        self.lookup = {v: (i, upper) for i, (a, b) in enumerate(certificate.pairs)
                       for v, upper in ((a, True), (b, False))}
        self.rindex = {v: i for i, v in enumerate(certificate.resources)}
        self.resources = tuple(b for _, b in certificate.pairs)+certificate.resources
        self._consumed = sum(1 << v for v in {v for s, _, _ in word.program for v in s})

    def _pack(self, values, cap=None):
        state, mode = list(values), []
        for u, v in self.spec.pairs:
            first, second = values[u], values[v]
            gap = first-second
            mode.append((gap > 0)-(gap < 0))
            state[u], state[v] = (second, gap) if gap > 0 else (first, -gap)
        if cap is not None:
            state = [min(v, cap) for v in state]
        return tuple(mode), tuple(state)

    def _unpack(self, mode, state):
        values = list(state)
        for sign, (u, v) in zip(mode, self.spec.pairs):
            values[u] = state[u]+(state[v] if sign > 0 else 0)
            values[v] = state[u]+(state[v] if sign < 0 else 0)
        return tuple(values)

    def _visible(self, mode, variable):
        pair = self.lookup.get(variable)
        if pair is None:
            return variable
        i, upper = pair
        return None if mode[i] > 0 and upper or mode[i] < 0 and not upper else self.spec.pairs[i][0]

    def _journal(self):
        pool = self.word.pool
        plans = getattr(pool, '_extension_plans', None)
        if (journal := pool._journal) is not None and plans is not None and plans.get(self.word) is self:
            return journal

    def _phase(self, mode, state):
        active = sum(1 << i for v, i in self.rindex.items() if state[v])
        key = mode, active
        known = self.phases.get(key)
        if known is None:
            known = self.phases[key] = Phase(self, mode, active)
            if (journal := self._journal()) is not None:
                journal.add(None, known, sum(cache.__sizeof__() for cache in (known.edges, known.blocks, known._routes)))
        return known

    def _replay(self, mode, state, cap=None):
        values = list(state)
        gaps = [sign*state[v] for sign, (_, v) in zip(mode, self.spec.pairs)]
        def value(v):
            pair = self.lookup.get(v)
            if pair is None:
                return values[v]
            i, upper = pair
            u = self.spec.pairs[i][0]
            return values[u]+max(0, gaps[i] if upper else -gaps[i])
        for sources, guards, targets in self.word.program:
            if not all(value(v) for v in guards):
                continue
            amount = min(value(v) for v in sources)
            if not amount:
                continue
            if cap is not None:
                amount = min(amount, cap)
            source_pair = self.lookup.get(sources[0])
            if source_pair is not None:
                i, upper = source_pair
                u, _ = self.spec.pairs[i]
                if len(sources) == 2:
                    values[u] = 0
                else:
                    if upper:
                        raise ValueError('upper unary violates pair certificate')
                    gaps[i] = values[u]+max(gaps[i], 0)
                    values[u] = 0
            else:
                for source in sources:
                    values[source] -= amount
            touched = {}
            for target in targets:
                pair = self.lookup.get(target)
                if pair is None:
                    values[target] += amount
                    if cap is not None:
                        values[target] = min(values[target], cap)
                else:
                    i, upper = pair
                    touched[i] = touched.get(i, 0) | (1 if upper else 2)
            for i, bits in touched.items():
                u, _ = self.spec.pairs[i]
                gap = gaps[i]
                if bits == 3:
                    values[u] += amount
                elif bits == 1:
                    if gap < 0:
                        values[u] += min(amount, -gap)
                    gaps[i] += amount
                else:
                    if gap > 0:
                        values[u] += min(amount, gap)
                    gaps[i] -= amount
                if cap is not None:
                    values[u] = min(values[u], cap)
                    if gaps[i] > 0:
                        gaps[i] = min(gaps[i], cap)
        for gap, (_, v) in zip(gaps, self.spec.pairs):
            values[v] = abs(gap)
        return tuple((gap > 0)-(gap < 0) for gap in gaps), tuple(values)

    def _cap(self, mode, state):
        pr = sum(w*x for w, x in zip(self.spec.weights, state))
        pl = sum(w*x for w, x in zip(self.spec.lower_weights, state))
        rmax = max((state[v] for sign, (_, v) in zip(mode, self.spec.pairs) if sign < 0), default=0)
        return pr+pl+rmax+1

    @staticmethod
    def _zero(route, variable):
        if variable is None:
            return None
        prefix, cycle, barrier = route
        for step, mask in enumerate(prefix):
            if not mask >> variable & 1:
                return step
        for step, mask in enumerate(cycle, len(prefix)):
            if not mask >> variable & 1:
                return step
        if not cycle and barrier is not None and not barrier >> variable & 1:
            return len(prefix)
        return None

    def _run(self, values, steps=None, variable=None):
        mode, state = self._pack(values)
        cap = None if variable is None else self._cap(mode, state)
        if cap is not None:
            state = tuple(min(v, cap) for v in state)
        elapsed, capped = 0, {}
        while steps is None or steps:
            observed = self._visible(mode, variable) if variable is not None else None
            if variable is not None and observed is not None and not state[observed]:
                return elapsed
            phase = self._phase(mode, state)
            mask = _mask(state)
            fuels = tuple(state[v] if sign < 0 else 0 for sign, (_, v) in zip(mode, self.spec.pairs))
            fuel_cap = cap if cap is not None else max(fuels+tuple(state[v] for v in self.spec.resources), default=0)+1
            route = phase._route(0, mask, limit=steps, stop=observed, probe=state, cap=fuel_cap)
            zero = self._zero(route, observed) if variable is not None else None
            limit = steps if zero is None else zero if steps is None else min(steps, zero)
            event = phase._event(0, route, state, limit, fuel_cap, capped)
            if event is None:
                if variable is not None:
                    return None if zero is None else elapsed+zero
                state, debit = phase._shadow(0, route, state, steps, cap, capped)
                state = list(state)
                for v, amount in zip(phase.resources, debit):
                    state[v] -= amount
                return self._unpack(mode, state)
            safe = event-1
            if safe:
                state, debit = phase._shadow(0, route, state, safe, cap, capped)
                state = list(state)
                for v, amount in zip(phase.resources, debit):
                    state[v] -= amount
                state = tuple(state)
                elapsed += safe
                if steps is not None:
                    steps -= safe
            mode, state = self._replay(mode, state, cap)
            elapsed += 1
            if steps is not None:
                steps -= 1
        return self._unpack(mode, state)

    def _apply(self, values, steps):
        return values if not steps else self._run(values, steps)

    def _first_zero(self, values, variable):
        if not values[variable]:
            return 0
        if not self._consumed >> variable & 1:
            return None
        return self._run(values, variable=variable)

    def snapshot(self):
        return self.spec.snapshot()

