"""Affine feedback clocks with independent child state."""

from dataclasses import dataclass, field
from math import isqrt, lcm

from hierarchy_clock import _Program, _first_sample, _sample_observation
from hierarchy_feedback_ray import FeedbackPrefix, _Declined, _Replay, _body, _prepare
from l0_dynamic import binomial_value


def _mask(values):
    return sum(1 << v for v in values)


@dataclass(frozen=True, slots=True)
class _PaidClock:
    first_amount: int
    change: int

    def ticks(self, passes):
        return self.first_amount*passes+self.change*(passes*(passes-1)//2)

    bounded_ticks = ticks

    def first(self, wanted, horizon, *, lower=0, ceiling=None, bounded=False):
        if not wanted:
            return 0
        a, b = self.first_amount, self.change
        if not b:
            if not a:
                return None
            date = (wanted+a-1)//a
        elif b > 0:
            linear = 2*a-b
            date = (isqrt(linear*linear+8*b*wanted)-linear)//(2*b)
            if self.ticks(date) < wanted:
                date += 1
        else:
            ceiling = self.ticks(horizon) if ceiling is None else ceiling
            return _first_sample(self.ticks, wanted, horizon, lower, ceiling)
        return date if date <= horizon else None

    def sampled(self, orbit, horizon):
        if not any(orbit.zeros):
            return None, True
        a, b = self.first_amount, self.change
        if not b:
            return orbit.stride(0, a, 1, horizon), False
        for tick in range(1, orbit.prefix):
            if orbit.zeros[tick]:
                date = self.first(tick, horizon)
                if date is not None and self.ticks(date) == tick:
                    return date, False
        start = self.first(orbit.prefix, horizon)
        if start is not None:
            start = max(1, start)
            period = orbit.period
            limit = period if not b*(period-1) % 2 else 2*period
            phase = (self.ticks(start)-orbit.prefix) % period
            stride = (a+b*start) % period
            bend = b % period
            for at in range(start, min(horizon+1, start+limit)):
                if orbit.zeros[orbit.prefix+phase]:
                    return at, False
                phase = (phase+stride) % period
                stride = (stride+bend) % period
        return None, False


_FACTORIALS = (1, 1, 2, 6, 24, 120, 720, 5040, 40320, 362880, 3628800, 39916800, 479001600)
_MIN_INVERSION_BITS = 64


def _positive_crossing(ticks, coefficients, wanted, low, high):
    """Search within ticks(low) < wanted <= ticks(high), or decline."""
    from resources import _ceil_root

    best = None
    # Any positive term alone gives an upper bound. Select by cheap bit
    # length before invoking the exact root, especially when the leading
    # coefficient is small compared with a lower-degree term.
    for degree, coefficient in enumerate(coefficients[1:], 1):
        if coefficient:
            needed = (wanted*_FACTORIALS[degree]-1)//coefficient+1
            exponent = ((needed-1).bit_length()+degree-1)//degree
            bound = degree-1+(1 << exponent)
            if best is None or bound < best[0]:
                best = bound, degree, needed
    _, degree, needed = best
    high = min(high, degree-1+_ceil_root(needed, degree))
    for _ in range(32):
        if low+1 >= high:
            return high
        total = ticks(high)
        before = ticks(high-1)
        if before < wanted:
            return high
        # Convexity gives P(k)-P(k-s) <= s*(P(k)-P(k-1)). A floor
        # division thus moves to a point still at or above the threshold.
        slope = total-before
        jump = (total-wanted)//slope
        high-=jump
    return None


@dataclass(frozen=True, slots=True)
class _PolynomialPaidClock:
    coefficients: tuple

    def ticks(self, passes):
        return binomial_value(self.coefficients, passes)

    bounded_ticks = ticks

    def first(self, wanted, horizon, *, lower=0, ceiling=None, bounded=False):
        if not wanted:
            return 0
        if ceiling is None:
            ceiling = self.ticks(horizon)
        if ceiling >= wanted and horizon-lower > 8:
            near = lower+8
            paid = self.ticks(near)
            if paid >= wanted:
                horizon, ceiling = near, paid
            elif self.ticks(horizon-8) < wanted:
                lower = max(near, horizon-8)
            else:
                lower, horizon = near, horizon-8
                coefficients = self.coefficients
                if (horizon.bit_length() >= _MIN_INVERSION_BITS and
                        3 < len(coefficients) <= len(_FACTORIALS) and not coefficients[0] and
                        coefficients[-1] > 0 and all(v >= 0 for v in coefficients)):
                    date = _positive_crossing(self.ticks, coefficients, wanted, lower, horizon)
                    if date is not None:
                        return date
        return _first_sample(self.ticks, wanted, horizon, lower, ceiling)

    def sampled(self, orbit, horizon):
        if not any(orbit.zeros):
            return None, True
        for tick in range(1, orbit.prefix):
            if orbit.zeros[tick]:
                date = self.first(tick, horizon)
                if date is not None and self.ticks(date) == tick:
                    return date, False
        start = self.first(orbit.prefix, horizon)
        if start is None:
            return None, False
        start = max(1, start)
        period = orbit.period
        c = self.coefficients
        differences = [binomial_value(c[j:], start) % period for j in range(len(c))]
        initial = differences.copy()
        # For L divisible by j*period, binom(L,j) vanishes modulo period.
        cycle = period*lcm(*range(1, len(c)))
        count = min(cycle, horizon-start+1)
        for offset in range(min(count, 4096)):
            if orbit.zeros[orbit.prefix+(differences[0]-orbit.prefix) % period]:
                return start+offset, False
            for j in range(len(differences)-1):
                differences[j] = (differences[j]+differences[j+1]) % period
            if differences == initial:
                return None, False
        return (None, False) if count <= 4096 else None


@dataclass(slots=True)
class _Payload:
    body: _Program
    calls: tuple
    sources: int
    targets: int
    probes: dict = field(default_factory=dict)

    @property
    def writes(self):
        return self.sources | self.targets

    def clock(self, payments):
        first = change = 0
        for i in self.calls:
            a, b = payments[i]
            first += a
            change += b
        return _PaidClock(first, change)

    def polynomial_clock(self, payments):
        total = [0]*(1+max(len(payments[i]) for i in self.calls))
        for i in self.calls:
            for j, value in enumerate(payments[i], 1):
                total[j] += value
        while len(total) > 1 and not total[-1]:
            total.pop()
        if len(total) <= 3:
            total.extend([0]*(3-len(total)))
            return _PaidClock(total[1], total[2])
        return _PolynomialPaidClock(tuple(total))

    def observe(self, stop):
        probe = self.probes.get(stop)
        if probe is None:
            probe = self.body.observe(stop)
            if len(self.probes) < 4:
                self.probes[stop] = probe
        return probe

    def apply(self, original, output, ticks, shared):
        if ticks:
            entry = self.body.entry(original)
            result = self.body.analysis.apply(entry, ticks)
            for v, value, start in zip(self.body.coordinates, result, entry):
                if self.writes >> v & 1:
                    output[v] = output[v]+value-start if shared >> v & 1 else value


def _affine_core(body, live, values, horizon):
    exact = _Replay(values, (0,)*len(values), 0)
    try:
        exact.run(body)
        first = tuple(b-a for a, b in zip(values, exact.values))
        replay = _Replay(values, first, horizon-1)
        payments = []
        replay.run(body, payments)
    except _Declined:
        return None
    second = tuple(b-a for a, b in zip(first, replay.rates))
    if replay.values != exact.values or any(second[v] for v in live):
        return None
    return replay.last+1, first, second, payments


@dataclass(slots=True)
class _Projection:
    body: tuple
    reads: tuple
    shared: int
    payloads: tuple
    clip: tuple | None

    def _cut(self, values, clocks, horizon):
        if self.clip is None:
            return False
        guard, region = self.clip
        if not values[guard]:
            return False
        clock = clocks[region]
        if not clock.ticks(horizon):
            return False
        probe = self.payloads[region].observe(guard)
        entry = probe.entry(values)
        zero = probe.known_zero(entry)
        if zero is None:
            limit = clock.ticks(horizon)
            if limit > 4096:
                return None
            zero = probe.analysis.first_zero_until(entry, limit, probe.variable)
        if zero.status != 'FOUND':
            return False
        return clock.first(zero.steps, horizon) or False

    def run(self, values, horizon, stop, dates, exact_pass, *, polynomial=False, full_body=None):
        from l0_linear import _polynomial_first
        if polynomial:
            from hierarchy_feedback_newton import exact_sample, first_zero, proof_budget, prove, state_at
            from l0_dynamic import _Exhausted
            budget = proof_budget()

        state = list(values)
        elapsed = pieces = 0
        while pieces < 3:
            remaining = horizon-elapsed
            if polynomial:
                proof = prove(self.body, state, remaining, budget, reads=self.reads,
                              minimum=1 if elapsed else 2, maximum=5)
                if proof is None:
                    if full_body is not None and not pieces and elapsed < 2 and any(
                            type(op) is not tuple and (not state[op.timer] or
                                op.guard is not None and not state[op.guard]) for op in self.body):
                        try:
                            state = exact_sample(full_body, state, (0,)*len(state))
                        except _Declined:
                            break
                        elapsed += 1
                        if stop is not None and not state[stop]:
                            if not dates:
                                values[:] = state
                            return elapsed, True, False
                        continue
                    break
                length = proof.length
                clocks = tuple(payload.polynomial_clock(proof.payments) for payload in self.payloads)
            else:
                proof = _affine_core(self.body, self.reads, state, remaining)
                if proof is None:
                    break
                length, first, second, payments = proof
                clocks = tuple(payload.clock(payments) for payload in self.payloads)
            pieces += 1
            crossing = self._cut(state, clocks, length)
            if crossing is None:
                break
            prefix = crossing-1 if crossing else length
            found = False
            if stop is not None and prefix:
                owner = next((i for i, payload in enumerate(self.payloads) if payload.sources >> stop & 1), None)
                if owner is None and polynomial:
                    try:
                        date = first_zero(proof.curves[stop], prefix, budget)
                    except _Exhausted:
                        break
                elif owner is None:
                    date = _polynomial_first(state[stop], first[stop], second[stop], 'STOP')
                else:
                    payload = self.payloads[owner]
                    sampled = _sample_observation(payload.observe(stop), clocks[owner], state, prefix,
                                                  not payload.targets >> stop & 1)
                    if sampled is None:
                        break
                    date = sampled[0]
                if date is not None and date <= prefix:
                    prefix, found = date, True
            if not dates or not found and prefix < remaining:
                if polynomial:
                    output = state_at(proof.curves, prefix)
                else:
                    pairs = prefix*(prefix-1)//2
                    output = [x+prefix*d+pairs*c for x, d, c in zip(state, first, second)]
                for payload, clock in zip(self.payloads, clocks):
                    payload.apply(state, output, clock.ticks(prefix), self.shared)
                state = output
            elapsed += prefix
            if found or elapsed == horizon:
                if not dates:
                    values[:] = state
                return elapsed, found, False
            if crossing or polynomial:
                exact_pass(state)
                elapsed += 1
                found = stop is not None and not state[stop]
                if found or elapsed == horizon:
                    if not dates:
                        values[:] = state
                    return elapsed, found, False
        if elapsed > 1 and pieces:
            values[:] = state
            return FeedbackPrefix(elapsed)
        return None


def _footprints(rows):
    sources = guards = targets = 0
    for s, g, t in rows:
        sources |= _mask(s)
        guards |= _mask(g)
        targets |= _mask(t)
    return sources, sources | guards, targets


def _compile(word, group, calls, ordinary, bodies, clip):
    clipped = 0 if clip is None else 1 << clip
    sources, reads, targets = _footprints(ordinary)
    core_reads, core_writes = reads & ~clipped, sources | targets
    headers = []
    for _, call, _ in calls:
        guards = () if call.guard is None else (call.guard,)
        counter = () if call.counter is None else (call.counter,)
        headers.append(((call.timer,), guards, counter))
        core_reads |= (1 << call.timer) | (_mask(guards) & ~clipped)
        core_writes |= (1 << call.timer) | _mask(counter)
    tagged = [(i, pc, row, _mask(row[0]+row[1]), _mask(row[0]+row[2]))
              for i, rows in enumerate(bodies) for pc, row in enumerate(rows)]
    retained = set()
    while True:
        previous = len(retained)
        for i, pc, _, reads, writes in tagged:
            if (i, pc) not in retained and (reads & core_writes or writes & core_reads):
                retained.add((i, pc))
                core_reads |= reads
                core_writes |= writes
        if len(retained) == previous:
            break
    if clipped & (core_reads | core_writes):
        return None
    if not retained or len(retained) == len(tagged) and not core_writes & ~core_reads:
        return None
    core = [[] for _ in bodies]
    remainder = [[] for _ in bodies]
    for i, pc, row, _, _ in tagged:
        (core if (i, pc) in retained else remainder)[i].append(row)
    by_body = {}
    for i, rows in enumerate(remainder):
        if rows:
            by_body.setdefault(tuple(rows), []).append(i)
    profile, clip_owner = [], None
    shared, reads, writes = 0, core_reads, core_writes
    for rows, indices in by_body.items():
        source, reads_here, target = _footprints(rows)
        writes_here = source | target
        if reads & writes_here or writes & reads_here:
            return None
        shared |= writes & writes_here
        reads |= reads_here
        writes |= writes_here
        if source & clipped:
            if len(indices) != 1 or calls[indices[0]][1].guard != clip:
                return None
            clip_owner = clip, len(profile)
        payload = _Program.prepare(word.pool, ((0, row) for row in rows))
        profile.append(_Payload(payload, tuple(indices), source, target))
    if clip is not None and clip_owner is None:
        return None
    indices = {pc: i for i, (pc, _, _) in enumerate(calls)}
    events = []
    for pc, op in enumerate(group.operations):
        i = indices.get(pc)
        if i is None:
            events.extend((0, row) for row in op.rows)
        else:
            events.append((1, headers[i]))
            events.extend((0, row) for row in core[i])
            events.append((2, None))
    read_slots = tuple(v for v in range(word.width) if (core_reads | clipped) >> v & 1)
    return _Projection(_prepare(events), read_slots, shared, tuple(profile), clip_owner)


def _profile(word, group):
    calls = group.activation
    if len(calls) > 8 or any(call.flat is None for _, call, _ in calls):
        return None
    indices = {pc for pc, _, _ in calls}
    ordinary = tuple(row for pc, op in enumerate(group.operations) if pc not in indices for row in op.rows)
    bodies = tuple(call.flat.rows for _, call, _ in calls)
    if len(ordinary)+sum(map(len, bodies)) > 128:
        return None
    ports = tuple(_footprints(rows) for rows in bodies)
    guards = [(i, call.guard) for i, (_, call, _) in enumerate(calls)
              if call.guard is not None and ports[i][0] >> call.guard & 1]
    if len(guards) == 1:
        owner, guard = guards[0]
        bit = 1 << guard
        source, _, target = _footprints(ordinary)
        if not bit & (source | target) and all(
                i == owner or not bit & (s | t) for i, (s, _, t) in enumerate(ports)):
            # A sibling header may read the clip, but only the owning body
            # changes it. Replay the complete root pass at its cut.
            projected = _compile(word, group, calls, ordinary, bodies, guard)
            if projected is not None:
                return projected
    return _compile(word, group, calls, ordinary, bodies, None)


def run_projected_feedback(word, group, values, horizon, stop, dates, exact_pass, *,
                           ledger_only=False, polynomial=False):
    cache = getattr(word.pool, '_hierarchy_feedback_split', None)
    if cache is None:
        cache = word.pool._hierarchy_feedback_split = {}, set()
    accepted, rejected = cache
    key = word, id(group)
    if key not in accepted:
        if key in rejected or len(accepted) >= 32:
            return None
        plan = _profile(word, group)
        if plan is None:
            if len(rejected) < 64:
                rejected.add(key)
            return None
        accepted[key] = plan
    plan = accepted[key]
    if not polynomial and ledger_only != (not plan.payloads):
        return None
    return plan.run(values, horizon, stop, dates, exact_pass, polynomial=polynomial,
                    full_body=_body(word, group) if polynomial else None)
