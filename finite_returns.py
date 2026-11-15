"""Certified finite impulse returns, without changing PID syntax.

Certificates and exact positive operators are shared. Numeric gaps, caps and
affine envelopes belong to a query. All public observations use original pass
boundaries; clock buffers never enter a support-mask key.
"""
from bisect import bisect_left
from collections import deque
from dataclasses import dataclass
from itertools import islice
from math import gcd, isqrt
from sys import getsizeof

from d0 import Support, _next_support
from d0_guarded import _add
from pid import _integer


def _eye(n):
    return tuple(tuple(int(i == j) for j in range(n)) for i in range(n))


def _mv(a, x):
    return tuple(sum(c*x[j] for j, c in enumerate(row) if c) for row in a)


def _mm(a, b):
    n = len(a)
    out = [[0]*n for _ in range(n)]
    for i, row in enumerate(a):
        for k, c in enumerate(row):
            if c:
                for j, d in enumerate(b[k]):
                    if d:
                        out[i][j] += c*d
    return tuple(map(tuple, out))


def _sub(a, b):
    return tuple(tuple(c-d for c, d in zip(row, other)) for row, other in zip(a, b))


def _literal(rows, values, delta_indices=None):
    out = list(values)
    flows = [] if delta_indices is not None else None
    gaps = [] if delta_indices is not None else None
    for sources, guards, targets in rows:
        source = sources[0]
        delta = len(sources) == 2
        amount = out[source]
        if delta:
            other = out[sources[1]]
            if gaps is not None:
                gaps.append(amount-other)
            if other < amount:
                amount = other
        if amount and guards and not all(out[v] for v in guards):
            amount = 0
        if amount:
            if delta:
                out[source] -= amount
                out[sources[1]] -= amount
            else:
                out[source] = 0
            for v in targets:
                out[v] += amount
        if delta and flows is not None:
            flows.append(amount)
    return (tuple(out), tuple(flows), tuple(gaps)) if flows is not None else tuple(out)


def _matrix(rows, width, selected=None):
    out = [list(row) for row in _eye(width)]
    for sources, guards, targets in rows:
        if guards:
            raise ValueError('matrix requires a fixed unguarded face')
        if len(sources) == 2 and selected is None:
            continue
        source = sources[0] if len(sources) == 1 else sources[selected]
        amount = out[source][:]
        for v in sources:
            out[v] = [c-d for c, d in zip(out[v], amount)]
        for v in targets:
            out[v] = [c+d for c, d in zip(out[v], amount)]
    return tuple(map(tuple, out))


def _fixed(a):
    p = _eye(len(a))
    for h in range(len(a)+1):
        q = _mm(a, p)
        if q == p:
            return h, p
        p = q
    return None


def _dag(rows):
    edges = {}
    for sources, _, targets in rows:
        if len(sources) == 1:
            edges.setdefault(sources[0], set()).update(targets)
    degree = {v: 0 for v in edges}
    for targets in edges.values():
        for v in targets:
            if v in degree:
                degree[v] += 1
    queue = [v for v, d in degree.items() if not d]
    for v in queue:
        for w in edges[v]:
            if w in degree:
                degree[w] -= 1
                if not degree[w]:
                    queue.append(w)
    return tuple(queue) if len(queue) == len(degree) else None


@dataclass(frozen=True, slots=True)
class ReturnSpec:
    kind: int                 # 1 comparable, 2 monomial, 3 Euclid, 4 terminal guards
    width: int
    program: tuple
    data: tuple

    def snapshot(self):
        return 1, self.kind, self.width, self.program, self.data


def _private(rows):
    pcs = tuple(i for i, row in enumerate(rows) if len(row[0]) == 2)
    banks = tuple(row[0] for row in rows if len(row[0]) == 2)
    owner = {}
    for j, pair in enumerate(banks):
        for v in pair:
            if v in owner:
                return None
            owner[v] = j
    if not pcs or any(v in owner for row in rows if len(row[0]) == 1 for v in row[0]):
        return None
    return pcs, banks


def _return_core(rows, banks):
    needed = {v for pair in banks for v in pair}
    selected = set()
    changed = True
    while changed:
        changed = False
        for pc, (sources, guards, targets) in enumerate(rows):
            if needed.intersection(sources+targets):
                selected.add(pc)
                for v in sources+guards:
                    if v not in needed:
                        needed.add(v)
                        changed = True
    return selected


def _finite_bank_events(rows, banks, selected):
    """Last external-bank cut, or None if its positive event graph cycles.

    Every external initial packet can first act in pass 1. A producer routes
    it to the next consumer PC, costing one pass exactly when it wraps. For
    bank deliveries, add one if that pass has already visited the bank delta.
    Starting every event at pass 1 is a conservative simultaneous seeding.
    A delta impulse starts no later, so this also bounds its return kernel.
    """
    ordinary = sorted(i for i in selected if len(rows[i][0]) == 1)
    consumers = {}
    for pc in ordinary:
        consumers.setdefault(rows[pc][0][0], []).append(pc)
    edges = {pc: set() for pc in ordinary}
    bankset = {v for pair in banks for v in pair}
    finals = set()
    for pc in ordinary:
        for v in rows[pc][2]:
            if v in bankset:
                finals.add(pc)
            available = consumers.get(v)
            if available:
                nxt = next((q for q in available if q > pc), available[0])
                edges[pc].add(nxt)
    parents = {pc: set() for pc in ordinary}
    for pc, targets in edges.items():
        for q in targets:
            parents[q].add(pc)
    ancestors = set(finals)
    queue = list(finals)
    for pc in queue:
        for q in parents[pc]:
            if q not in ancestors:
                ancestors.add(q)
                queue.append(q)
    degree = {pc: len(parents[pc] & ancestors) for pc in ancestors}
    queue = [pc for pc, d in degree.items() if not d]
    latest = dict.fromkeys(ancestors, 1)
    for pc in queue:
        for q in edges[pc] & ancestors:
            latest[q] = max(latest[q], latest[pc]+int(q < pc))
            degree[q] -= 1
            if not degree[q]:
                queue.append(q)
    if len(queue) != len(ancestors):
        return None
    bank_pc = {v: pc for pc, row in enumerate(rows) if len(row[0]) == 2 for v in row[0]}
    return max((latest[pc]+int(pc > bank_pc[v]) for pc in ancestors for v in rows[pc][2]
                if v in bankset), default=1)


def _kernels(rows, width, pcs, banks, selected, horizon):
    # No delta consumption is present in an impulse response. Banks are
    # terminals for ordinary rows. Differences below are positive arrivals.
    count = len(pcs)
    result = [[None]*count for _ in banks]
    index = {pc: j for j, pc in enumerate(pcs)}
    events = tuple((index[pc] if len(sources) == 2 else -1, sources[0], targets)
                   for pc, (sources, _, targets) in enumerate(rows) if pc in index or pc in selected)
    for injected in range(count):
        x = [0]*width
        previous = [(0, 0)]*count
        channels = [[] for _ in banks]
        for lag in range(horizon+2):
            for j, source, targets in events:
                if j >= 0:
                    a, b = banks[j]
                    old_a, old_b = previous[j]
                    next_a, next_b = x[a], x[b]
                    if next_a == old_a and next_b == old_b:
                        channels[j].append((0, 0))
                    else:
                        previous[j] = next_a, next_b
                        channels[j].append((next_a-old_a, next_b-old_b))
                    if not lag and j == injected:
                        for v in targets:
                            x[v] += 1
                elif x[source]:
                    q = x[source]
                    x[source] = 0
                    for v in targets:
                        x[v] += q
        for j in range(count):
            if channels[j][-1] != (0, 0):
                raise ValueError('finite response certificate disagrees with impulse')
            result[j][injected] = tuple(channels[j])
    last = max((lag for row in result for channel in row for lag, pair in enumerate(channel)
                if pair != (0, 0)), default=0)
    return horizon, tuple(tuple(tuple(channel[:last+1]) for channel in row) for row in result)


def _potential_ages(rows, width):
    """All-mode monomial certificate, including competing ordinary consumers."""
    private = _private(rows)
    if private is None or len(private[0]) != 1 or _dag(rows) is None:
        return None
    consumed = {v for sources, _, _ in rows for v in sources}
    guards = tuple(sorted({v for _, gs, _ in rows for v in gs}))
    if consumed.intersection(guards):
        return None
    pc = private[0][0]
    ordinary = rows[pc+1:]+rows[:pc]
    consumers, arrivals = {}, {}
    for i, (sources, _, targets) in enumerate(ordinary):
        consumers.setdefault(sources[0], []).append(i)
        for v in targets:
            arrivals.setdefault(v, []).append(i)
    order = _dag(ordinary)
    distances = [None]*len(ordinary)
    inf = width+1
    injection = rows[pc][2]
    for v in order:
        producers = arrivals.get(v, ())
        minimum, maximum = [inf]*(len(producers)+1), [-1]*(len(producers)+1)
        for z in range(len(producers)-1, -1, -1):
            found = distances[producers[z]]
            minimum[z], maximum[z] = minimum[z+1], maximum[z+1]
            if found is not None:
                minimum[z] = min(minimum[z], found[0])
                maximum[z] = max(maximum[z], found[1])
        lo, hi = (0, 0) if v in injection else (inf, -1)
        cursor = 0
        for event in consumers[v]:
            while cursor < len(producers) and producers[cursor] < event:
                found = distances[producers[cursor]]
                if found is not None:
                    lo, hi = min(lo, found[0]), max(hi, found[1])
                cursor += 1
            lower = min(lo, minimum[cursor]+1)
            upper = max(hi, maximum[cursor]+1 if maximum[cursor] >= 0 else -1)
            if lower < inf:
                distances[event] = lower, upper
    ages = []
    for v in private[1][0]:
        options = [distances[q] for q in arrivals.get(v, ()) if distances[q] is not None]
        if not options:
            ages.append(0)
        else:
            lo, hi = min(x[0] for x in options)+1, max(x[1] for x in options)+1
            if lo != hi:
                return None
            ages.append(lo)
    return pc, tuple(ages), guards


def recognition(program, width):
    rows = program
    try:
        if type(width) is not int:
            width = _integer(width, 'width')
        if type(rows) is not tuple or any(type(row) is not tuple or
                                        any(type(role) is not tuple for role in row) for row in rows):
            rows = tuple(tuple(tuple(role) for role in row) for row in rows)
    except (TypeError, ValueError):
        return None
    normalized = None
    has_delta = guarded = False
    for pc, row in enumerate(rows):
        if len(row) != 3:
            return None
        sources, guards, targets = row
        if not 1 <= len(sources) <= 2 or len(guards) > 2 or len(targets) > 2:
            return None
        variables = sources + guards + targets
        if any(type(v) is not int for v in variables):
            try:
                row = tuple(tuple(_integer(v, 'variable') for v in role) for role in row)
            except (TypeError, ValueError):
                return None
            if normalized is None:
                normalized = list(rows)
            normalized[pc] = row
            variables = row[0] + row[1] + row[2]
        if min(variables) < 0 or max(variables) >= width or len(set(variables)) != len(variables):
            return None
        has_delta |= len(sources) == 2
        guarded |= bool(guards)
    if not has_delta:
        return None
    if normalized is not None:
        rows = tuple(normalized)
    private = _private(rows)
    if guarded:
        proof = _potential_ages(rows, width)
        if proof is not None:
            return ReturnSpec(4, width, rows, proof)
    if private is not None:
        pcs, banks = private
        selected = _return_core(rows, banks)
        horizon = None if any(rows[pc][1] for pc in selected) else _finite_bank_events(rows, banks, selected)
        if horizon is not None:
            horizon, kernels = _kernels(rows, width, pcs, banks, selected, horizon)
            oriented, gamma, shared = [], [], {}
            for j, pair in enumerate(banks):
                differences = tuple(tuple(a-b for a, b in channel) for channel in kernels[j])
                if all(c >= 0 for channel in differences for c in channel):
                    oriented.append(pair)
                    gamma.append(tuple(shared.setdefault(channel, channel) for channel in differences))
                elif all(c <= 0 for channel in differences for c in channel):
                    oriented.append(pair[::-1])
                    opposite = (tuple(-c for c in channel) for channel in differences)
                    gamma.append(tuple(shared.setdefault(channel, channel) for channel in opposite))
                else:
                    break
            else:
                return ReturnSpec(1, width, rows, (pcs, tuple(oriented), horizon, tuple(gamma)))
            if len(pcs) == 1 and not guarded and _dag(rows) is not None:
                channels = tuple(tuple((i, pair[j]) for i, pair in enumerate(kernels[0][0]) if pair[j])
                                 for j in (0, 1))
                if all(len(channel) == 1 and channel[0][0] > 0 for channel in channels):
                    (p, a), (q, b) = channels[0][0], channels[1][0]
                    return ReturnSpec(2, width, rows, (pcs[0], banks[0], p, q, a, b))
    if not guarded and sum(len(row[0]) == 2 for row in rows) == 1 and _dag(rows) is not None:
        data = _euclid_certificate(rows, width)
        if data is not None:
            return ReturnSpec(3, width, rows, data)
    return None


spec = recognition


def _euclid_certificate(rows, width):
    pc = next(i for i, row in enumerate(rows) if len(row[0]) == 2)
    rotated = (rows[pc],)+rows[pc+1:]+rows[:pc]
    a = _matrix(rotated[1:], width)
    fixed = _fixed(a)
    if fixed is None:
        return None
    h, p = fixed
    v = tuple(int(i in rows[pc][2])-int(i in rows[pc][0]) for i in range(width))
    u = _mv(a, v)
    vectors = [tuple(row[j] for row in p) for j in range(width)]
    packet = u
    for _ in range(h+1):
        vectors.append(packet)
        packet = _mv(a, packet)
    sources = rows[pc][0]
    for orientation in (0, 1):
        first, second = sources[orientation], sources[1-orientation]
        canonical = tuple(_matrix(rotated, width, selected) for selected in (orientation, 1-orientation))
        valid = True
        for w in vectors:
            f, s = w[first], w[second]
            for matrix, expected in zip(canonical, ((f, s-f), (s, f-s))):
                actual = _mv(matrix, w)
                if (actual[first], actual[second]) != expected:
                    valid = False
                    break
            if not valid:
                break
        if not valid:
            continue
        repeat = _matrix(rows, width, orientation)
        minus = _sub(repeat, _eye(width))
        cube = _mm(minus, _mm(minus, minus))
        power = _eye(width)
        for prefix in range(width+2):
            if not any(c for row in _mm(power, cube) for c in row):
                background = _matrix(tuple(row for row in rows if len(row[0]) == 1), width)
                return (pc, orientation, h, prefix, repeat,
                        _matrix(rows, width, 1-orientation), _matrix(rows[:pc], width),
                        background, _fixed(background)[0])
            power = _mm(repeat, power)
    return None


def restore_spec(program, width, saved):
    current = recognition(program, width)
    if current is None or current.snapshot() != saved:
        raise ValueError('finite-return certificate differs from original word')
    return current


class _OrdinaryFace:
    __slots__ = ('analysis', 'mapping')
    def __init__(self, analysis, mapping):
        self.analysis, self.mapping = analysis, mapping
    def apply(self, values, steps):
        if self.analysis is None:
            return tuple(values)
        out = list(values)
        selected = tuple(values[v] for v in self.mapping)
        applied = self.analysis.apply(selected, steps)
        for v, value in zip(self.mapping, applied):
            out[v] = value
        return tuple(out)
    def _first_zero(self, values, variable):
        if not values[variable]:
            return 0
        local = bisect_left(self.mapping, variable)
        if local == len(self.mapping) or self.mapping[local] != variable:
            return None
        return self.analysis._first_zero(tuple(values[v] for v in self.mapping), local)


@dataclass(slots=True)
class _FaceWord:
    program: tuple
    width: int
    pool: object


class Plan:
    __slots__ = ('word', 'spec', 'modes', 'faces', 'recipe_factory', '_mono',
                 'guard_events', '_guard_writes', '_owner')

    def __init__(self, word, certificate=None, recipe_factory=None, *, owner=None):
        self.word = word
        self._owner = owner
        self.spec = recognition(word.program, word.width) if certificate is None else certificate
        if self.spec is None or self.spec.program != word.program or self.spec.width != word.width:
            raise ValueError('expected a certified finite-return component')
        self.modes = {} if self.spec.kind == 1 else None
        self.faces = {} if self.spec.kind == 4 else None
        self.recipe_factory = recipe_factory
        self._mono = None
        self.guard_events = {} if self.spec.kind == 4 else None
        self._guard_writes = (sum(1 << v for v in set(self.spec.data[2]).intersection(
            v for _, _, targets in word.program for v in targets)) if self.spec.kind == 4 else 0)

    def _changed(self, owned=0):
        if (journal := self.word.pool._journal) is not None:
            if self._owner is not None:
                journal.extension(self._owner, owned)
            else:
                journal.retained += owned

    def snapshot(self):
        return self.spec.snapshot()

    def durable(self):
        """References only: root serializer owns object IDs and transactions."""
        return self.spec.snapshot(), self.modes, self.faces

    def rebind(self, pool):
        self.word.pool = pool
        for mode in (self.modes or {}).values():
            mode.support.pool = pool
        for face in (self.faces or {}).values():
            if isinstance(face, Plan):
                face.rebind(pool)
            elif face.analysis is not None:
                face.analysis.pool = pool

    def _apply(self, values, steps):
        if not steps:
            return tuple(values)
        if self.spec.kind == 4:
            return self._guarded(values, steps, None)
        if self.spec.kind == 3:
            return self._euclid(values, steps, None)
        if self.spec.kind == 2:
            return self._monomial().apply(values, steps)
        return self._comparable(values, steps, None)

    def _first_zero(self, values, variable):
        if not values[variable]:
            return 0
        if not any(variable in row[0] for row in self.word.program):
            return None
        if self.spec.kind == 4:
            return self._guarded(values, None, variable)
        if self.spec.kind == 3:
            return self._euclid(values, None, variable)
        if self.spec.kind == 2:
            return self._monomial().first_zero(values, variable)
        return self._comparable(values, None, variable)

    def _monomial(self):
        if self._mono is None:
            from finite_returns_monomial import Descriptor
            self._mono = Descriptor(self.spec)
            if self.word.pool._journal is not None:
                from d0_journal import runtime_bytes
                self._changed(runtime_bytes(self._mono, (self.spec,)))
        return self._mono

    def _ordinary(self, rows):
        mapping = tuple(sorted({v for row in rows for role in row for v in role}))
        if not mapping:
            return _OrdinaryFace(None, mapping)
        positions = {v: i for i, v in enumerate(mapping)}
        rows = tuple(tuple(tuple(positions[v] for v in role) for role in row) for row in rows)
        if self.recipe_factory is not None:
            analysis = self.recipe_factory(rows, len(mapping))
        else:
            from components import _split, Analysis
            analysis = Analysis(self.word.pool, _split(self.word.pool, tuple((0, row) for row in rows), len(mapping)))
        return _OrdinaryFace(analysis, mapping)

    def _face(self, positive):
        face = self.faces.get(positive)
        if face is None:
            rows = tuple((s, (), t) for s, g, t in self.word.program if all(positive >> v & 1 for v in g))
            certificate = recognition(rows, self.word.width)
            if certificate is None:
                if any(len(row[0]) == 2 for row in rows):
                    raise ValueError('all-mode certificate failed to produce an admitted face')
                face = self._ordinary(rows)
            else:
                word = _FaceWord(rows, self.word.width, self.word.pool)
                face = Plan(word, certificate, self.recipe_factory, owner=self._owner)
            self.faces[positive] = face
            if self.word.pool._journal is not None:
                from d0_journal import runtime_bytes
                shared = (self.word.pool, self._owner, self.recipe_factory)
                if isinstance(face, _OrdinaryFace) and face.analysis is not None:
                    shared += (face.analysis.recipe,)
                self._changed(32+runtime_bytes(face, shared))
        return face

    def _guarded(self, values, steps, variable):
        _, _, guards = self.spec.data
        values, elapsed = tuple(values), 0
        while True:
            positive = sum(1 << v for v in guards if values[v])
            inactive = self._guard_writes & ~positive
            event = None
            if inactive:
                mask = _mask(values)
                if mask in self.guard_events:
                    event = self.guard_events[mask]
                else:
                    event = self.guard_events[mask] = self._guard_event(mask, positive, inactive)
                    self._changed(32)
            if event is None:
                face = self._face(positive)
                if variable is None:
                    return face._apply(values, steps) if isinstance(face, Plan) else face.apply(values, steps)
                answer = face._first_zero(values, variable)
                return None if answer is None else elapsed+answer
            count = event if steps is None else min(event, steps)
            for _ in range(count):
                values = _literal(self.word.program, values)
                elapsed += 1
                if variable is not None and not values[variable]:
                    return elapsed
            if steps is not None:
                steps -= count
                if not steps:
                    return values

    def _guard_event(self, mask, positive, inactive):
        frozen = tuple((sum(1 << v for v in sources), sum(1 << v for v in targets), len(sources) == 1)
                       for sources, guards, targets in self.word.program if all(positive >> v & 1 for v in guards))
        for delay in range(1, 2*self.word.width+3):
            following = mask
            for sources, targets, unary in frozen:
                if following & sources == sources:
                    if unary:
                        following ^= sources
                    following |= targets
            if following & inactive:
                return delay
            if following == mask:
                return None
            mask = following
        return None

    def _euclid(self, values, steps, variable):
        pc, orientation, warm, polynomial, repeat, swap, prefix, background, fixed = self.spec.data
        values, elapsed = tuple(values), 0
        rows = self.word.program
        def literal_one(x):
            return _literal(rows, x)
        for _ in range(warm):
            if steps == 0:
                return values
            values = literal_one(values)
            elapsed += 1
            if steps is not None:
                steps -= 1
            elif not values[variable]:
                return elapsed
        sources = rows[pc][0]
        while steps != 0:
            a, b = (sum(c*x for c, x in zip(prefix[sources[i]], values) if c)
                    for i in (orientation, 1-orientation))
            if not a or not b:
                count = fixed if steps is None else min(fixed, steps)
                for _ in range(count):
                    values = _mv(background, values)
                    elapsed += 1
                    if steps is not None:
                        steps -= 1
                    elif not values[variable]:
                        return elapsed
                return None if steps is None else values
            if a >= b:
                values = literal_one(values)
                elapsed += 1
                if steps is not None:
                    steps -= 1
                elif not values[variable]:
                    return elapsed
                continue
            length = (b-1)//a
            if steps is not None:
                length = min(length, steps)
            for _ in range(min(polynomial, length)):
                values = _mv(repeat, values)
                elapsed += 1
                length -= 1
                if steps is not None:
                    steps -= 1
                elif not values[variable]:
                    return elapsed
            if not length:
                continue
            next_value = _mv(repeat, values)
            following = _mv(repeat, next_value)
            if variable is not None:
                v, nxt, after = values[variable], next_value[variable], following[variable]
                root = _quadratic_zero(v, nxt-v, after-2*nxt+v, 1, length)
                if root is not None:
                    return elapsed+root
            triangle = length*(length-1)//2
            values = tuple(a+length*(b-a)+triangle*(c-2*b+a)
                           for a, b, c in zip(values, next_value, following))
            elapsed += length
            if steps is not None:
                steps -= length
        return values

    def _comparable(self, values, steps, variable):
        return _comparable(self, values, steps, variable)


def _quadratic_zero(value, first, second, lower, upper):
    a, b, c = second, 2*first-second, 2*value
    if not a:
        if not b:
            return lower if not c else None
        return -c//b if -c % b == 0 and lower <= -c//b <= upper else None
    discriminant = b*b-4*a*c
    if discriminant < 0:
        return None
    root = isqrt(discriminant)
    if root*root != discriminant:
        return None
    candidates = [q//(2*a) for q in (-b-root, -b+root)
                  if q % (2*a) == 0 and lower <= q//(2*a) <= upper]
    return min(candidates) if candidates else None


def _mask(values, width=None):
    return sum(1 << i for i, value in enumerate(values if width is None else values[:width]) if value)


class _PhaseSupport(Support):
    __slots__ = ('owner',)

    def __init__(self, owner):
        super().__init__(owner.plan.word.pool, (), -1)
        self.owner, self.width = owner, owner.width

    @property
    def _return_word(self):
        return self.owner.plan._owner

    def successor(self, mask):
        return self.owner.edge(mask)[0]

    def _never_zero(self, variable):
        return False


class _Mode:
    """One positive D0 phase. Only original coordinates select its faces."""
    __slots__ = ('plan', 'signs', 'larger', 'edges', 'blocks', 'support', 'width', 'size', 'lag',
                 'fixed', '_fir')

    def __init__(self, plan, signs):
        self.plan, self.signs = plan, signs
        _, banks, _, gamma = plan.spec.data
        self.width = plan.word.width
        self.lag = max((len(channel)-1 for row in gamma for channel in row), default=0)
        self.size = self.width+len(banks)*self.lag
        self.larger = sum(1 << (pair[0] if sign > 0 else pair[1])
                          for pair, sign in zip(banks, signs) if sign)
        self.edges, self.blocks = {}, {}
        self.fixed = None
        self._fir = None
        if any(row[1] for row in plan.word.program):
            self.support = _PhaseSupport(self)
        else:
            # The original block is closed: numeric history cannot add bits.
            # Its binary matrix shares the ordinary D0 trajectory pool.
            _, operator = self.edge(0)
            columns = [0]*self.width
            for i, row in enumerate(operator.rows()[:self.width]):
                for j, c in row:
                    if c and j < self.width:
                        columns[j] |= 1 << i
            columns = tuple(columns)
            self.fixed = columns, operator
            shared = plan.word.pool._supports.get(columns)
            if shared is None:
                shared = plan.word.pool._supports[columns] = Support(
                    plan.word.pool, columns, len(plan.word.pool._supports))
                if (journal := plan.word.pool._journal) is not None:
                    journal.add(2, shared, getsizeof(columns))
            self.support = shared

    def edge(self, mask):
        if self.fixed is not None:
            columns, operator = self.fixed
            return _next_support(columns, mask), operator
        known = self.edges.get(mask)
        if known is not None:
            return known
        from resources import get_operator
        _, banks, _, gamma = self.plan.spec.data
        count, n, size = len(banks), self.width, self.size
        rows = [((i, 1),) for i in range(size)]
        flows = [None]*count
        debits = [()]*count
        following, j = mask, 0
        for sources, guards, targets in self.plan.word.program:
            if len(sources) == 2:
                for i, channel in enumerate(gamma[j]):
                    for lag, c in enumerate(channel):
                        if c:
                            term = flows[i] if not lag else rows[n+(lag-1)*count+i]
                            if term is None:
                                raise ValueError('noncausal current-pass return')
                            debits[j] = _add(debits[j], term if c == 1 else
                                             tuple((v, c*a) for v, a in term))
                source = banks[j][int(self.signs[j] > 0)]
                amount = rows[source]
                positive = bool(following >> source & 1)
                flows[j] = amount
                j += 1
                for v in sources:
                    rows[v] = ()
                    following &= ~(1 << v)
            else:
                if not all((following | self.larger) >> v & 1 for v in guards):
                    continue
                source = sources[0]
                amount = rows[source]
                positive = bool(following >> source & 1)
                rows[source] = ()
                following &= ~(1 << source)
            for v in targets:
                rows[v] = _add(rows[v], amount)
                if positive:
                    following |= 1 << v
        # History does not feed original rows, guards, or the mask above.
        for lag in range(self.lag, 1, -1):
            for j in range(count):
                rows[n+(lag-1)*count+j] = ((n+(lag-2)*count+j, 1),)
        if self.lag:
            for j in range(count):
                rows[n+j] = flows[j]
        zero = (0,)*size
        dense = []
        for row in rows:
            if row:
                values = list(zero)
                for i, coefficient in row:
                    values[i] = coefficient
                dense.append(tuple(values))
            else:
                dense.append(zero)
        matrix = self.plan.word.pool._matrix(tuple(dense))
        operator = get_operator(self.plan.word.pool, matrix, tuple(debits))
        known = self.edges[mask] = following, operator
        self.plan._changed(32+getsizeof(known))
        return known

    def block(self, mask, count):
        key = mask, count
        known = self.blocks.get(key)
        if known is not None:
            return known
        if count == 0:
            from resources import get_operator
            operator = get_operator(self.plan.word.pool, self.plan.word.pool._identity(self.size),
                                    ((),)*len(self.signs))
            known = mask, operator
        elif count == 1:
            known = self.edge(mask)
        else:
            middle, first = self.block(mask, count//2)
            following, second = self.block(middle, count-count//2)
            known = following, second.after(first)
        self.blocks[key] = known
        self.plan._changed(32+getsizeof(key)+(getsizeof(known) if count != 1 else 0))
        return known

    def walk(self, mask, limit, variable, probe, fuel, cap):
        current, states, seen = mask, [], {}
        debit = (0,)*len(fuel)
        while current not in self.support.nodes and current not in seen:
            if variable is not None and not (current | self.larger) >> variable & 1:
                return len(states), 0, None, len(states)
            if limit is not None and len(states) == limit:
                return len(states), 0, None, None
            seen[current] = len(states)
            states.append(current)
            current, op = self.edge(current)
            if any(fuel):
                probe, extra = _operator_apply(op, probe, 1, cap)
                debit = tuple(min(cap, a+b) for a, b in zip(debit, extra))
                if any(f and d >= f for f, d in zip(fuel, debit)):
                    return len(states), 0, None, None
        self.support._populate(mask)
        node = self.support.nodes[mask]
        zero = None
        if variable is not None and not self.larger >> variable & 1:
            from d0 import _Masks
            for i, bits in enumerate(_Masks(node, node.distance+len(node.cycle.states))):
                if not bits >> variable & 1:
                    zero = i
                    break
        cycle_mask = node.cycle.states[node.phase]
        return node.distance, len(node.cycle.states), cycle_mask, zero

    def advance(self, route, mask, values, steps, cap, capped=None):
        mu, period, cycle_mask, _ = route
        debit = (0,)*len(self.signs)
        first = min(mu, steps)
        if first:
            _, op = self.block(mask, first)
            values, debit = _operator_apply(op, values, 1, cap, capped)
        if steps <= mu:
            return values, debit
        if not period:
            raise ValueError('attempt to advance beyond a bounded phase route')
        turns, tail = divmod(steps-mu, period)
        if turns:
            _, op = self.block(cycle_mask, period)
            values, extra = _operator_apply(op, values, turns, cap, capped)
            debit = _debit_add(debit, extra, cap)
        if tail:
            _, op = self.block(cycle_mask, tail)
            values, extra = _operator_apply(op, values, 1, cap, capped)
            debit = _debit_add(debit, extra, cap)
        return values, debit

    def event(self, route, mask, values, fuel, limit, cap):
        if not any(fuel) or limit == 0:
            return None
        capped = {}
        def spent(count):
            return self.advance(route, mask, values, count, cap, capped)[1]
        def crosses(count):
            return any(f and d >= f for f, d in zip(fuel, spent(count)))
        mu, period, cycle_mask, _ = route
        if not period or limit is not None and limit <= mu:
            upper = mu if limit is None else min(mu, limit)
            if not crosses(upper):
                return None
            lower = 1
        elif mu and crosses(mu):
            upper = mu
            lower = 1
        else:
            state, initial = self.advance(route, mask, values, mu, cap, capped)
            remaining = tuple(max(0, f-d) if f else 0 for f, d in zip(fuel, initial))
            _, op = self.block(cycle_mask, period)
            turns = None if limit is None else (limit-mu)//period
            # The history support may still grow inside an original-mask
            # cycle. Verify recipes on its forward closure, never only on
            # the currently nonzero history coordinates.
            live = _mask(state)
            while True:
                following = live
                for i, row in enumerate(op.rows()):
                    if any(live >> j & 1 for j, _ in row):
                        following |= 1 << i
                if following == live:
                    break
                live = following
            proof = op.observers(tuple(int(live >> j & 1) for j in range(self.size)))
            if proof is not None:
                from resources import _crossing
                candidates = [_crossing(recipe, row, state, f)
                              for recipe, row, f in zip(proof, op.b, remaining) if f]
                candidates = [k for k in candidates if k is not None]
                critical = min(candidates) if candidates else None
                if critical is not None and turns is not None and critical > turns:
                    critical = None
            else:
                clock = None
                if len(self.signs) == 1 and self.lag and self.size >= 4:
                    if self._fir is None:
                        self._fir = {}
                    if op not in self._fir:
                        from positive_fir import Clock
                        self._fir[op] = Clock.from_operator(op, self.width)
                        if (journal := self.plan.word.pool._journal) is not None:
                            from d0_journal import runtime_bytes
                            journal.retained += 32+runtime_bytes(self._fir[op])
                    clock = self._fir[op]
                critical = (clock.first_crossing(state, remaining[0], turns) if clock is not None else
                            _cycle_event(op, state, remaining, turns, cap, capped))
            if critical is None:
                if limit is None or limit == mu+turns*period:
                    return None
                lower, upper = mu+turns*period+1, limit
                if not crosses(upper):
                    return None
            else:
                lower, upper = mu+(critical-1)*period+1, mu+critical*period
        while lower < upper:
            middle = (lower+upper)//2
            if crosses(middle):
                upper = middle
            else:
                lower = middle+1
        return lower


def _debit_add(a, b, cap):
    return tuple(x+y if cap is None else min(cap, x+y) for x, y in zip(a, b))


def _operator_apply(operator, values, count, cap=None, capped=None):
    from resources import _Capped
    if cap is None:
        current = operator
    elif capped is None:
        current = _Capped(operator, cap)
    else:
        current = capped.get(operator)
        if current is None:
            current = capped[operator] = _Capped(operator, cap)
    values = tuple(values) if cap is None else tuple(min(cap, v) for v in values)
    debit = (0,)*len(operator.b)
    bit = 0
    while count:
        if count & 1:
            values, extra = current.square(bit).dot(values)
            if cap is not None:
                values = tuple(min(cap, v) for v in values)
            debit = _debit_add(debit, extra, cap)
        count >>= 1
        bit += 1
    return values, debit


def _cycle_event(operator, values, fuel, limit, cap, capped):
    """Positive block clock; history stays outside the support trajectory."""
    if limit == 0:
        return None
    def spent(k):
        return _operator_apply(operator, values, k, cap, capped)[1]
    n = len(values)
    early, later = spent(n), spent(2*n)
    if not any(f and d >= f for f, d in zip(fuel, later)):
        if not any(f and b > a for f, a, b in zip(fuel, early, later)):
            return None
    current = capped[operator]
    if limit is None:
        bit = 0
        while True:
            _, debit = current.square(bit).dot(values)
            if any(f and d >= f for f, d in zip(fuel, debit)):
                break
            bit += 1
    else:
        bit = limit.bit_length()-1
    elapsed, state, accumulated = 0, values, (0,)*len(fuel)
    for index in range(bit, -1, -1):
        count = 1 << index
        if limit is not None and elapsed+count > limit:
            continue
        following, extra = current.square(index).dot(state)
        total = _debit_add(accumulated, extra, cap)
        if not any(f and d >= f for f, d in zip(fuel, total)):
            elapsed += count
            state, accumulated = following, total
    return None if limit is not None and elapsed == limit else elapsed+1


def _encode(values, gaps, banks, history, lag, cap=None):
    out = list(values)
    for (u, v), h in zip(banks, gaps):
        out[u if h > 0 else v] -= abs(h)
    if lag:
        for flow in islice(reversed(history), lag):
            out.extend(flow)
        out.extend((0,)*(len(banks)*max(0, lag-len(history))))
    return tuple(out) if cap is None else tuple(min(cap, v) for v in out)


def _decode(values, gaps, banks, width):
    out = list(values[:width])
    for (u, v), h in zip(banks, gaps):
        out[u if h > 0 else v] += abs(h)
    return tuple(out)


def _replay_capped(plan, values, gaps, cap):
    pcs, banks, _, gamma = plan.spec.data
    n, count = plan.word.width, len(banks)
    lag = (len(values)-n)//count
    out, gaps, flows = list(values), list(gaps), [0]*count
    index = {pc: j for j, pc in enumerate(pcs)}
    def positive(v):
        for (u, w), h in zip(banks, gaps):
            if v == u:
                return out[v] > 0 or h > 0
            if v == w:
                return out[v] > 0 or h < 0
        return out[v] > 0
    for pc, (sources, guards, targets) in enumerate(plan.word.program):
        if len(sources) == 2:
            j = index[pc]
            increment = 0
            for i, channel in enumerate(gamma[j]):
                for age, c in enumerate(channel):
                    if c:
                        q = flows[i] if not age else values[n+(age-1)*count+i]
                        increment = min(cap, increment+c*q)
            old = gaps[j]
            u, v = banks[j]
            q = out[v] if old > 0 else min(out[u], min(cap, out[v]-old))
            gaps[j] = 1 if old > 0 else min(1, old+increment)
            for v in sources:
                out[v] = 0
            flows[j] = q
        elif all(positive(v) for v in guards):
            q = out[sources[0]]
            out[sources[0]] = 0
        else:
            continue
        for v in targets:
            out[v] = min(cap, out[v]+q)
    if lag:
        out[n:n+count] = flows
        for age in range(2, lag+1):
            out[n+(age-1)*count:n+age*count] = values[n+(age-2)*count:n+(age-1)*count]
    return tuple(out), tuple(gaps)


def _comparable(plan, values, steps, variable):
    pcs, banks, horizon, gamma = plan.spec.data
    lag = max((len(channel)-1 for row in gamma for channel in row), default=0)
    history = deque(maxlen=lag) if lag and horizon > lag+8 else []
    values, elapsed = tuple(values), 0
    oriented = tuple(pair == plan.word.program[pc][0] for pc, pair in zip(pcs, banks))
    gaps = (0,)*len(banks)
    for _ in range(horizon):
        if steps == 0:
            return values
        values, q, rawgaps = _literal(plan.word.program, values, pcs)
        if lag:
            history.append(q)
        gaps = tuple(h if same else -h for h, same in zip(rawgaps, oriented))
        elapsed += 1
        if steps is not None:
            steps -= 1
        elif not values[variable]:
            return elapsed
    cap = None if variable is None else max((max(-h, 0) for h in gaps), default=0)+1
    state = _encode(values, gaps, banks, history, lag, cap)
    if cap is not None:
        gaps = tuple(min(1, h) for h in gaps)
    while steps != 0:
        signs = tuple((h > 0)-(h < 0) for h in gaps)
        mode = plan.modes.get(signs)
        if mode is None:
            mode = plan.modes[signs] = _Mode(plan, signs)
            if (journal := plan.word.pool._journal) is not None:
                owned = getsizeof(mode.edges)+getsizeof(mode.blocks)
                if mode.fixed is None:
                    owned += getsizeof(mode.support)+getsizeof(mode.support.nodes)+getsizeof(mode.support.zeros)
                journal.add(None, mode, owned)
        fuel = tuple(-h if h < 0 else int(h == 0) for h in gaps)
        fuel = tuple(f if any(c for channel in row for c in channel) else 0
                     for f, row in zip(fuel, gamma))
        threshold_cap = max(fuel, default=0)+1 if cap is None else cap
        mask = _mask(state, plan.word.width)
        probe = tuple(min(threshold_cap, v) for v in state)
        route = mode.walk(mask, steps, variable, probe, fuel, threshold_cap)
        mu, period, _, zero = route
        limit = steps if steps is not None else zero
        if not period:
            limit = mu if limit is None else min(limit, mu)
        event = mode.event(route, mask, probe, fuel, limit, threshold_cap)
        if event is None:
            if variable is not None:
                return None if zero is None else elapsed+zero
            state, debit = mode.advance(route, mask, state, steps, None)
            gaps = tuple(h+d for h, d in zip(gaps, debit))
            return _decode(state, gaps, banks, plan.word.width)
        if event > 1:
            state, debit = mode.advance(route, mask, state, event-1, cap)
            gaps = tuple(h+d if cap is None or h <= 0 else 1 for h, d in zip(gaps, debit))
        if cap is None:
            current = _decode(state, gaps, banks, plan.word.width)
            current, q, rawgaps = _literal(plan.word.program, current, pcs)
            gaps = tuple(h if same else -h for h, same in zip(rawgaps, oriented))
            previous = state
            state = _encode(current, gaps, banks, (), 0)
            if lag:
                start = plan.word.width
                state += q+previous[start:start+(lag-1)*len(banks)]
        else:
            state, gaps = _replay_capped(plan, state, gaps, cap)
        elapsed += event
        if steps is not None:
            steps -= event
        else:
            physical = _mask(state, plan.word.width)
            for (u, v), h in zip(banks, gaps):
                if h:
                    physical |= 1 << (u if h > 0 else v)
            if not physical >> variable & 1:
                return elapsed
    return _decode(state, gaps, banks, plan.word.width)


def get_plan(word, certificate=None, recipe_factory=None):
    pool = word.pool
    if not hasattr(pool, '_finite_returns'):
        pool._finite_returns = {}
    plan = pool._finite_returns.get(word)
    if plan is None:
        plan = pool._finite_returns[word] = Plan(word, certificate, recipe_factory)
    return plan


def records(plan, operator_id, path=()):
    """Portable references; repeated path/cycle arrays are each emitted once."""
    if not callable(operator_id):
        operator_id = operator_id.__getitem__
    for signs, mode in (plan.modes or {}).items():
        for mask, (following, op) in mode.edges.items():
            yield 120, (path, signs, mask), (following, operator_id(op))
        for (mask, count), (following, op) in mode.blocks.items():
            yield 121, (path, signs, mask, count), (following, operator_id(op))
        if mode.fixed is not None:
            # Global Support serialization already owns these shared arrays.
            yield 129, (path, signs), mode.fixed[0]
            continue
        nodes = mode.support.nodes
        by_id = {id(node): mask for mask, node in nodes.items()}
        cycles, segments = set(), set()
        for mask, node in nodes.items():
            cycle = node.cycle.states
            cycle_id = cycle[0]
            if cycle_id not in cycles:
                cycles.add(cycle_id)
                yield 122, (path, signs, cycle_id), cycle
            segment = node.segment
            segment_id = segment[0] if segment else None
            join = by_id[id(node.join)] if node.join is not None else None
            if segment and segment_id not in segments:
                segments.add(segment_id)
                yield 123, (path, signs, segment_id), (segment, join)
            yield 124, (path, signs, mask), (node.successor, node.distance,
                cycle_id, node.phase, segment_id, node.offset, join)
        for (mask, variable), answer in mode.support.zeros.items():
            yield 127, (path, signs, mask, variable), answer
    for positive, face in (plan.faces or {}).items():
        yield 125, (path, positive), face.snapshot() if isinstance(face, Plan) else None
        if isinstance(face, Plan):
            yield from records(face, operator_id, path+(positive,))
    if plan._mono is not None:
        d = plan._mono
        yield 126, (path,), (d.H, d.P, d.W, d.Bmat)
    for mask, event in (plan.guard_events or {}).items():
        yield 128, (path, mask), event


def merge_topology(incoming, load_previous):
    """Union private support nodes while preserving their stored segment attachments."""
    segments, nodes = {}, {}
    for slot, key, value in incoming:
        if slot == 123:
            segments[key] = value
        elif slot == 124:
            nodes[key] = value
        else:
            yield slot, key, value
    if not nodes:
        return

    old_segments, old_nodes = {}, {}
    for slot, key, value in load_previous():
        (old_segments if slot == 123 else old_nodes)[key] = value
    for key, (path, join) in segments.items():
        previous = old_segments.get(key)
        if previous is None or previous == (path, join):
            continue
        old_path, old_join = previous
        if len(old_path) < len(path):
            short, following, long = old_path, old_join, path
        else:
            short, following, long = path, join, old_path
        if len(short) >= len(long) or long[:len(short)] != short or long[len(short)] != following:
            raise ValueError('conflicting finite-return segment')

    new_nodes, needed = {}, {}
    for key, value in nodes.items():
        previous = old_nodes.get(key)
        if previous is not None:
            # The last three fields encode a local partition of the same path.
            if previous[:4] != value[:4]:
                raise ValueError('conflicting finite-return graph node')
            continue
        successor, distance, cycle, phase, segment, offset, _ = value
        if distance:
            group, mask = key[:2], key[2]
            segment_key = (*group, segment)
            path, join = old_segments.get(segment_key) or segments[segment_key]
            anchor = old_nodes.get((*group, join)) or nodes.get((*group, join))
            if (anchor is None or not 0 <= offset < len(path) or path[offset] != mask or
                    successor != (path[offset+1] if offset+1 < len(path) else join) or
                    distance != len(path)-offset+anchor[1] or (cycle, phase) != anchor[2:4]):
                raise ValueError('incompatible finite-return prefix attachment')
            value = successor, distance, cycle, phase, segment, offset, join
            if segment_key not in old_segments:
                needed[segment_key] = path, join
        new_nodes[key] = value

    for key, value in needed.items():
        yield 123, key, value
    for key, value in new_nodes.items():
        yield 124, key, value


def restore_records(plan, saved, operators):
    """Validate source identities, then restore the shared immutable arrays."""
    from d0 import _Cycle, _CycleNode, _Node
    def at(path):
        if not isinstance(path, tuple):
            raise ValueError('invalid finite-return face path')
        target = plan
        for mask in path:
            if target.spec.kind != 4 or type(mask) is not int or mask < 0:
                raise ValueError('invalid finite-return face path')
            target = target._face(mask)
            if not isinstance(target, Plan):
                raise ValueError('ordinary face has no return phase')
        return target
    def phase(path, signs):
        target = at(path)
        if (target.spec.kind != 1 or not isinstance(signs, tuple) or
                len(signs) != len(target.spec.data[1]) or
                any(type(s) is not int or s not in (-1, 0, 1) for s in signs)):
            raise ValueError('invalid finite-return signs')
        known = target.modes.get(signs)
        if known is None:
            known = target.modes[signs] = _Mode(target, signs)
        return known
    def mask_checked(mode, mask):
        if type(mask) is not int or mask < 0 or mask.bit_length() > mode.width:
            raise ValueError('finite-return mask outside original width')
    for key, value in sorted(saved.get(125, {}).items(), key=lambda item: len(item[0][0])):
        if not isinstance(key, tuple) or len(key) != 2:
            raise ValueError('invalid finite-return face')
        path, positive = key
        target = at(path)
        if target.spec.kind != 4 or type(positive) is not int or positive < 0:
            raise ValueError('invalid finite-return face')
        guards = target.spec.data[2]
        if positive & ~sum(1 << v for v in guards):
            raise ValueError('finite-return face has a non-guard bit')
        face = target._face(positive)
        if value != (face.snapshot() if isinstance(face, Plan) else None):
            raise ValueError('finite-return face differs from its source')
    for slot in (120, 121):
        for key, value in saved.get(slot, {}).items():
            if not isinstance(key, tuple) or len(key) != (3 if slot == 120 else 4):
                raise ValueError('invalid finite-return operator key')
            path, signs, mask = key[:3]
            mode = phase(path, signs)
            mask_checked(mode, mask)
            if not isinstance(value, tuple) or len(value) != 2 or value[1] not in operators:
                raise ValueError('missing finite-return operator')
            if slot == 120:
                expected = mode.edge(mask)
            else:
                count = key[3]
                if type(count) is not int or count < 0:
                    raise ValueError('invalid finite-return block length')
                expected = mode.block(mask, count)
            if expected[0] != value[0] or expected[1] is not operators[value[1]]:
                raise ValueError('finite-return operator differs from original operations')
    for key, columns in saved.get(129, {}).items():
        if not isinstance(key, tuple) or len(key) != 2:
            raise ValueError('invalid finite-return shared graph')
        mode = phase(*key)
        if mode.fixed is None or mode.fixed[0] != columns:
            raise ValueError('finite-return shared graph differs from original block')
    cycles, segments = {}, {}
    for key, states in saved.get(122, {}).items():
        if not isinstance(key, tuple) or len(key) != 3:
            raise ValueError('invalid finite-return cycle')
        path, signs, identity = key
        mode = phase(path, signs)
        if (not isinstance(states, tuple) or not states or len(set(states)) != len(states) or
                identity != states[0] or identity != min(states)):
            raise ValueError('invalid finite-return cycle')
        for a, b in zip(states, states[1:]+states[:1]):
            mask_checked(mode, a)
            if mode.edge(a)[0] != b:
                raise ValueError('disconnected finite-return cycle')
        cycles[key] = _Cycle(states)
    for key, value in saved.get(123, {}).items():
        if not isinstance(key, tuple) or len(key) != 3 or not isinstance(value, tuple) or len(value) != 2:
            raise ValueError('invalid finite-return segment')
        path, signs, identity = key
        mode = phase(path, signs)
        segment, join = value
        if not isinstance(segment, tuple) or not segment or segment[0] != identity:
            raise ValueError('invalid finite-return segment')
        for a, b in zip(segment, segment[1:]+(join,)):
            mask_checked(mode, a)
            mask_checked(mode, b)
            if mode.edge(a)[0] != b:
                raise ValueError('disconnected finite-return segment')
        segments[key] = segment, join
    node_records = list(saved.get(124, {}).items())
    for key, value in node_records:
        if not isinstance(key, tuple) or len(key) != 3 or not isinstance(value, tuple) or len(value) != 7:
            raise ValueError('invalid finite-return node')
        if any(type(v) is not int or v < 0 for v in (value[1], value[3], value[5])):
            raise ValueError('invalid finite-return node distances')
    for key, value in sorted(node_records, key=lambda item: item[1][1]):
        path, signs, mask = key
        mode = phase(path, signs)
        mask_checked(mode, mask)
        following, distance, cycle_id, which, segment_id, offset, join_mask = value
        cycle = cycles.get((path, signs, cycle_id))
        if cycle is None or which >= len(cycle.states) or mode.edge(mask)[0] != following:
            raise ValueError('invalid finite-return node cycle')
        if not distance:
            if (mask != cycle.states[which] or segment_id is not None or offset or join_mask is not None or
                    following != cycle.states[(which+1) % len(cycle.states)]):
                raise ValueError('invalid finite-return cycle node')
            segment, join = (), None
        else:
            info = segments.get((path, signs, segment_id))
            join = mode.support.nodes.get(join_mask)
            if (info is None or join is None or info[1] != join_mask or
                    offset >= len(info[0]) or info[0][offset] != mask or
                    distance != len(info[0])-offset+join.distance or
                    cycle is not join.cycle or which != join.phase):
                raise ValueError('invalid finite-return prefix node')
            segment = info[0]
        mode.support.nodes[mask] = (_Node(following, distance, cycle, which, segment, offset, join)
                                    if distance else _CycleNode(following, cycle, which))
    for key, answer in saved.get(127, {}).items():
        if not isinstance(key, tuple) or len(key) != 4:
            raise ValueError('invalid finite-return zero cache')
        path, signs, mask, variable = key
        mode = phase(path, signs)
        mask_checked(mode, mask)
        if type(variable) is not int or not 0 <= variable < mode.width:
            raise ValueError('invalid finite-return zero variable')
        if mode.support.first_zero(mask, variable) != answer:
            raise ValueError('invalid finite-return zero answer')
    for key, value in saved.get(126, {}).items():
        if not isinstance(key, tuple) or len(key) != 1:
            raise ValueError('invalid monomial reader')
        target = at(key[0])
        if target.spec.kind != 2:
            raise ValueError('monomial reader has a different source')
        d = target._monomial()
        if value != (d.H, d.P, d.W, d.Bmat):
            raise ValueError('monomial reader differs from its source')
    for key, value in saved.get(128, {}).items():
        if not isinstance(key, tuple) or len(key) != 2:
            raise ValueError('invalid monotone-guard clock')
        target = at(key[0])
        mask = key[1]
        if (target.spec.kind != 4 or type(mask) is not int or mask < 0 or
                mask.bit_length() > target.word.width):
            raise ValueError('invalid monotone-guard mask')
        guards = target.spec.data[2]
        positive = mask & sum(1 << v for v in guards)
        inactive = target._guard_writes & ~positive
        if not inactive or target._guard_event(mask, positive, inactive) != value:
            raise ValueError('monotone-guard clock differs from original PCs')
        target.guard_events[mask] = value
    if any(slot not in range(120, 130) for slot in saved):
        raise ValueError('unknown finite-return cache slot')


__all__ = ['ReturnSpec', 'recognition', 'spec', 'restore_spec', 'Plan', 'get_plan', 'records', 'restore_records']
