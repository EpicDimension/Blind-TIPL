"""Ordered local reductions of calls with a bounded effective body."""

from contextvars import ContextVar
from dataclasses import dataclass, field


_MAX_PASSES = 4
_MAX_EVENTS = 256
_MAX_EMITTED = 512
_MAX_PRIVATE = 48
_LOWERING_DEPTH = ContextVar('hierarchy_lowering_depth', default=0)


def _mask(coordinates):
    return sum(1 << v for v in coordinates)


def _bits(mask):
    while mask:
        bit = mask & -mask
        yield bit.bit_length()-1
        mask ^= bit


def _firing_bound(atoms):
    """Max of the firing bounds of independent original components."""
    if len(atoms) == 1:
        return 1
    written = read = 0
    producers = {}
    for i, (sources, guards, targets, _) in enumerate(atoms):
        written |= sources | targets
        read |= sources | guards
        for v in _bits(targets):
            producers.setdefault(v, []).append(i)
    mutable = written & read
    parent = list(range(len(atoms)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first = {}
    links = [[] for _ in atoms]
    remaining = []
    for i, (sources, guards, targets, resets) in enumerate(atoms):
        for v in _bits(mutable & (sources | guards | targets)):
            parent[find(i)] = find(first.setdefault(v, i))
        earlier = {p for v in _bits(resets) for p in producers.get(v, ()) if p != i}
        remaining.append(len(earlier))
        for p in earlier:
            links[p].append(i)
    counts = [1]*len(atoms)
    queue = [i for i, n in enumerate(remaining) if not n]
    totals = {}
    for i in queue:
        group = find(i)
        total = totals.get(group, 0)+counts[i]
        if total > _MAX_PASSES:
            return None
        totals[group] = total
        for j in links[i]:
            counts[j] += counts[i]
            remaining[j] -= 1
            if not remaining[j]:
                queue.append(j)
    return max(totals.values()) if len(queue) == len(atoms) else None


def _symbolic_bound(rows, guard):
    """Prove stabilization or a cutoff on small D0 faces."""
    if len(rows) > 32 or any(len(s) != 1 for s, _, _ in rows):
        return None
    coordinates = sorted({v for row in rows for role in row for v in role})
    width = len(coordinates)
    conditional = any(g for _, g, _ in rows)
    if width > (5 if conditional else 12):
        return None
    local = {v: i for i, v in enumerate(coordinates)}
    observe = local.get(guard)
    code = tuple((local[s[0]], tuple(map(local.__getitem__, g)), tuple(map(local.__getitem__, t)))
                 for s, g, t in rows)
    empty = (0,)*width
    identity = tuple(tuple(int(i == j) for j in range(width)) for i in range(width))
    faces = range(1 << width) if conditional else ((1 << width)-1,)
    bound, full = 0, True
    for mask in faces:
        if observe is not None and not mask >> observe & 1:
            continue
        state = [row if mask >> i & 1 else empty for i, row in enumerate(identity)]
        for elapsed in range(1, _MAX_PASSES+2):
            before = tuple(state)
            for s, g, t in code:
                if not any(state[s]) or any(not any(state[v]) for v in g):
                    continue
                amount, state[s] = state[s], empty
                for v in t:
                    state[v] = tuple(a+b for a, b in zip(state[v], amount))
            if observe is not None and not any(state[observe]):
                if elapsed > _MAX_PASSES:
                    return None
                bound, full = max(bound, elapsed), False
                break
            if before == tuple(state):
                bound = max(bound, elapsed-1)
                if not conditional and observe is not None and not state[observe][observe]:
                    # The full positive cone cannot prove the other faces
                    # spend their whole timer.
                    full = False
                break
        else:
            return None
    if not conditional and observe is not None and full:
        # A nonnegative coefficient of the original positive guard is needed
        # at every observed boundary, not just in the final settled matrix.
        state = [int(i == observe) for i in range(width)]
        for _ in range(bound):
            for s, _, targets in code:
                amount, state[s] = state[s], 0
                for v in targets:
                    state[v] += amount
            if not state[observe]:
                full = False
                break
    return bound, full


def _body_bound(frame, guard):
    full = guard is None or not frame.sources >> guard & 1
    if len(frame.atoms) == 1:
        return 1, full
    if frame.original_flat:
        rows = tuple(row for _, row in frame.events)
        if (not full and not frame.targets >> guard & 1 and
                any(s == (guard,) and not g for s, g, _ in rows)):
            return 1, False
        symbolic = _symbolic_bound(rows, None if full else guard)
        if symbolic is not None:
            return symbolic
    return _firing_bound(frame.atoms), full


@dataclass(slots=True)
class _Frame:
    call: object = None
    events: list = field(default_factory=list)
    atoms: list = field(default_factory=list)
    sources: int = 0
    guards: int = 0
    targets: int = 0
    flat: bool = True
    original_flat: bool = True

    def atom(self, sources, guards, targets, resets):
        self.sources |= sources
        self.guards |= guards
        self.targets |= targets
        self.atoms.append((sources, guards, targets, resets))


def _gated(rows, flag, scratch):
    for sources, guards, targets in rows:
        if len(guards) < 2:
            yield sources, tuple(sorted((*guards, flag))), targets
        else:
            yield (flag,), guards, (scratch,)
            yield sources, (scratch,), targets
            yield (scratch,), (), (flag,)


def _emit(header, rows, passes, full, direct, base):
    (timer,), guards, counter = header
    if passes == 0:
        return (header,)
    if passes == 1 and full:
        gates = set((timer, *guards))
        if direct and all(not gates.intersection(s+t) and len(gates.union(g)) <= 2 for s, g, t in rows):
            return (*((s, tuple(sorted(gates.union(g))), t) for s, g, t in rows), header)
        unit, flag, scratch = base, base+2, base+3
        enable = (unit,), tuple(sorted(gates)), (flag,)
        return (enable, *_gated(rows, flag, scratch), ((flag,), (), (unit,)), header)
    unit, back, flag, scratch = range(base, base+4)
    debit = (timer, unit), guards, (back, flag)
    micro = (debit, ((back,), (), (unit,)), *_gated(rows, flag, scratch),
             ((flag,), (), counter))
    return (*(micro*passes), header)


def _timer_bounds(events):
    targets = {}
    for pc, (tag, row) in enumerate(events):
        if tag != 2:
            for target in row[2]:
                targets.setdefault(target, []).append(pc)
    candidates = []
    for pc, (tag, row) in enumerate(events):
        if tag != 1:
            continue
        (timer,), _, counter = row
        if timer not in targets:
            candidates.append((pc, timer, None))
        elif counter:
            c = counter[0]
            incoming = {i for v in (timer, c) for i in targets.get(v, ()) if i != pc}
            if all(events[i][0] == 0 and
                   (events[i][1][0], events[i][1][2]) in (((timer,), (c,)), ((c,), (timer,)))
                   for i in incoming):
                candidates.append((pc, timer, c))
    return tuple(candidates)


def _compile(word, events, bounded, proofs):
    stack = [_Frame()]
    changed = False
    for pc, (tag, row) in enumerate(events):
        frame = stack[-1]
        if tag == 0:
            sources, guards, targets = map(_mask, row)
            frame.events.append((0, row))
            frame.atom(sources, guards, targets, sources)
        elif tag == 1:
            stack.append(_Frame((pc, row)))
        else:
            child = stack.pop()
            frame = stack[-1]
            begin, header = child.call
            (timer,), guard, counter = header
            g = guard[0] if guard else None
            resets = (1 << timer) | (_mask(guard) & child.sources)
            frame.atom((1 << timer) | child.sources, _mask(guard) | child.guards,
                       _mask(counter) | child.targets, resets)
            frame.original_flat = False
            if begin not in proofs:
                proofs[begin] = _body_bound(child, g)
            if child.flat:
                limit, full = proofs[begin]
                if limit is None and begin in bounded:
                    limit = _MAX_PASSES
                if limit is not None:
                    macro = _emit(header, tuple(row for _, row in child.events), limit, full,
                                  g is None or not child.sources >> g & 1, word.width+4*begin)
                    if len(frame.events)+len(macro) <= _MAX_EMITTED:
                        frame.events.extend((0, row) for row in macro)
                        changed = True
                        continue
            frame.events.append((1, header))
            frame.events.extend(child.events)
            frame.events.append((2, None))
            frame.flat = False
    output = stack[0].events
    if not changed or len(output) > _MAX_EMITTED:
        return None
    if not output:
        return _Lowered(None, (), (), {})
    private = {v for _, row in output if row is not None for role in row for v in role
               if v >= word.width}
    if len(private) > _MAX_PRIVATE:
        return None
    from components import Analysis, _normalize, _split

    local, mapping = _normalize(output)
    layout = tuple((i, v) for i, v in enumerate(mapping) if v < word.width)
    indices = {v: i for i, v in layout}
    return _Lowered(Analysis(word.pool, _split(word.pool, local, len(mapping), canonical=True)),
                    mapping, layout, indices)


@dataclass(slots=True)
class _Lowered:
    analysis: object
    mapping: tuple
    layout: tuple
    indices: dict

    def run(self, word, values, steps, stop, dates):
        if self.analysis is None:
            return steps, False, stop is not None
        observed = self.indices.get(stop)
        if dates and observed is None:
            return steps, False, stop is not None
        width = word.width
        local = tuple(values[v] if v < width else int((v-width) % 4 == 0) for v in self.mapping)
        token = _LOWERING_DEPTH.set(_LOWERING_DEPTH.get()+1)
        try:
            if dates:
                result = self.analysis.first_zero_until(local, steps, observed)
                if result.status == 'FOUND':
                    return result.steps, True, False
                return steps, False, result.status == 'NEVER'
            if observed is None:
                output = self.analysis.apply(local, steps)
                elapsed, found = steps, False
            else:
                result = self.analysis.evaluate(local, steps, stop_variable=observed)
                output, elapsed, found = result.values, result.steps, result.terminated
        finally:
            _LOWERING_DEPTH.reset(token)
        for i, v in self.layout:
            values[v] = output[i]
        return elapsed, found, stop is not None and observed is None


@dataclass(slots=True)
class _Profile:
    events: tuple
    candidates: tuple
    proofs: dict = field(default_factory=dict)
    variants: dict = field(default_factory=dict)

    def prepare(self, word, values):
        accepted = []
        for pc, timer, counter in self.candidates:
            if pc in self.proofs and self.proofs[pc][0] is not None:
                continue
            budget = values[timer]+(values[counter] if counter is not None else 0)
            if budget <= _MAX_PASSES:
                accepted.append(pc)
        key = tuple(accepted)
        if key not in self.variants:
            if len(self.variants) >= 4:
                key = ()
            if key not in self.variants:
                plan = _compile(word, self.events, frozenset(key), self.proofs)
                key = tuple(pc for pc in key if self.proofs[pc][0] is None)
                self.variants[key] = plan
        return self.variants[key]


def run_bounded_group(word, group, values, steps, stop, dates):
    if steps < 8 or word.width > 128 or _LOWERING_DEPTH.get() >= 4:
        return None
    caches = getattr(word.pool, '_hierarchy_bounded_groups', None)
    if caches is None:
        caches = word.pool._hierarchy_bounded_groups = {}, set()
    cache, rejected = caches
    key = word, id(group)
    if key not in cache:
        if key in rejected or len(cache) >= 64:
            return None
        root_groups = word._hierarchy[0].groups
        if len(root_groups) == 1 and root_groups[0] is group:
            events = word.program if len(word.program) <= _MAX_EVENTS else None
        else:
            events = []
            for op in group.operations:
                start = getattr(op, 'start', None)
                count = len(op.rows) if start is None else op.end-start
                if len(events)+count > _MAX_EVENTS:
                    events = None
                    break
                if start is None:
                    events.extend((0, row) for row in op.rows)
                else:
                    events.extend(word.program[start:op.end])
            if events is not None:
                events = tuple(events)
        if events is None:
            if len(rejected) < 128:
                rejected.add(key)
            return None
        cache[key] = _Profile(events, _timer_bounds(events))
    profile = cache[key]
    plan = profile.prepare(word, values)
    if plan is None and not any(profile.proofs[pc][0] is None for pc, _, _ in profile.candidates):
        if len(rejected) < 128:
            del cache[key]
            rejected.add(key)
    return None if plan is None else plan.run(word, values, steps, stop, dates)
