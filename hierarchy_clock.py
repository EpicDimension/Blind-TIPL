"""Autonomous child clocks observed at complete caller passes."""

from dataclasses import dataclass, field
from math import gcd, isqrt

from d0_small_power import LIMIT_ERROR, _AGGREGATE_BITS, _INTEGER_BITS
from hierarchy_clock_ray import affine_run, quadratic_clock
from l0_generic import Zero, one_pass
from l0_projection import mask_code, stop_slice


_MATERIALIZED_GROWTH = 1 << 18
_RESIDENT_ORBIT_STATES = 4096
_UNKNOWN = object()


def _mask(coordinates):
    return sum(1 << v for v in coordinates)


def _ceil(amount, rate):
    return -(-amount//rate)


@dataclass(slots=True)
class _Program:
    analysis: object
    coordinates: tuple
    indices: dict

    @classmethod
    def prepare(cls, pool, events):
        from components import Analysis, _normalize, _split

        local, mapping = _normalize(events)
        analysis = Analysis(pool, _split(pool, local, len(mapping), canonical=True))
        return cls(analysis, mapping, {v: i for i, v in enumerate(mapping)})

    def entry(self, values):
        width = len(values)
        return tuple(values[v] if v < width else 0 for v in self.coordinates)

    def observe(self, original):
        from components import Analysis, Part, _split_flat, intern_recipe

        index = self.indices[original]
        pi, variable = self.analysis.recipe._routes[index]
        part = self.analysis.parts[pi]
        word = part.word
        mapping = tuple(self.coordinates[v] for v in part.local_to_global)
        rows = None if word.calls else word.program
        owner = (word, mapping, variable) if part.family == 'D0' else None
        projected = None if rows is None else stop_slice(rows, word.width, variable)
        if projected is not None:
            coordinates, rows, variable = projected
            mapping = tuple(mapping[v] for v in coordinates)
            recipe = _split_flat(word.pool, rows, len(mapping))
        else:
            recipe = intern_recipe(word.pool, word.width, (Part(word, tuple(range(word.width))),))
        return _Observation(Analysis(word.pool, recipe), mapping, variable, rows, owner=owner)


@dataclass(slots=True)
class _Observation:
    analysis: object
    coordinates: tuple
    variable: int
    rows: tuple | None
    monitor: object = None
    profile: object = None
    last: tuple | None = None
    owner: tuple | None = None

    def entry(self, values):
        width = len(values)
        return tuple(values[v] if v < width else 0 for v in self.coordinates)

    def advance(self, entry, steps):
        if not self.analysis.recipe.d0_complete:
            return self.analysis.apply(entry, steps)
        support = sum(1 << v for v, value in enumerate(entry) if value)
        following = self.analysis.mask_after(support, steps)
        return tuple((following >> v) & 1 for v in range(len(entry)))

    def _resident(self, values):
        if self.owner is None or values is None:
            return None
        word, mapping, variable = self.owner
        prepared = word.prepared
        if prepared is None:
            return None
        support = prepared.support
        if not support.nodes and not support.zeros:
            return None
        width = len(values)
        mask = sum(1 << i for i, v in enumerate(mapping) if v < width and values[v])
        return support, mask, variable

    def known_zero(self, entry, values=None):
        found = self._resident(values)
        if found is not None:
            support, mask, variable = found
            date = _resident_zero(support, mask, variable)
            if date is not _UNKNOWN:
                return Zero('NEVER', 0, 'D0-support', {}) if date is None else Zero('FOUND', date, 'D0-support', {})
        route = self.analysis.recipe._routes[self.variable]
        if route is None or self.analysis.parts[route[0]].supported:
            return self.analysis.first_zero_global(entry, self.variable)
        # A finite numeric quotient can still be very large. Use a bounded
        # observation first and let the clock supply the eventual horizon.
        answer = self.analysis.first_zero_until(entry, 32, self.variable)
        return None if answer.status == 'UP_TO' else answer

    def threshold(self, entry, wanted, horizon):
        rows = self.rows
        if (rows is None or len(rows) > 64 or len(entry) > 24 or
                any(len(s) != 1 for s, _, _ in rows) or not any(len(t) == 2 for _, _, t in rows)):
            return None
        if self.monitor is None:
            from components import Analysis, _split_flat

            remaining = len(entry)
            paid = self.variable
            program = (*rows, ((paid, remaining), (), ()), ((paid,), (), ()))
            pool = self.analysis.pool
            self.monitor = Analysis(pool, _split_flat(pool, program, remaining+1))
        answer = self.monitor.first_zero_until((*entry, wanted), horizon, len(entry))
        return (answer.steps if answer.status == 'FOUND' else None,)

    def orbit(self, entry, values=None):
        initial = None
        if self.owner is not None and self.last is not None:
            initial = sum(1 << v for v, value in enumerate(entry) if value)
            if self.last[0] == initial and self.last[1] is not None:
                return self.last[1]
        found = self._resident(values)
        if found is not None:
            support, mask, variable = found
            if _resident_orbit(support, mask):
                trajectory = support.trajectory(mask)
                result = _Orbit(len(trajectory.prefix), _ZeroMasks(trajectory.states, 1 << variable))
                if initial is None:
                    initial = sum(1 << v for v, value in enumerate(entry) if value)
                self.last = initial, result
                return result
        rows = self.rows
        if rows is None or len(entry) > 24 or len(rows) > 96:
            return None
        budget = min(512, 8192//max(1, len(rows)))
        if self.profile is None:
            if all(len(s) == 1 for s, _, _ in rows):
                self.profile = True, mask_code(rows)[1]
            else:
                self.profile = False, frozenset(v for sources, _, _ in rows for v in sources)
        boolean, code = self.profile
        if boolean and initial is None:
            initial = sum(1 << v for v, value in enumerate(entry) if value)
        elif not boolean:
            if any(entry[v].bit_length() > 512 for v in code):
                return None
            initial = tuple(value if v in code else int(bool(value)) for v, value in enumerate(entry))
        if self.last is not None and self.last[0] == initial:
            return self.last[1]
        seen, zeros = {}, []
        result = None
        if boolean:
            mask = initial
            bit = 1 << self.variable
            for at in range(budget):
                prior = seen.get(mask)
                if prior is not None:
                    result = _Orbit(prior, tuple(zeros))
                    break
                seen[mask] = at
                zeros.append(not mask & bit)
                for required, source, targets in code:
                    if mask & required == required:
                        mask = (mask ^ source) | targets
        else:
            state = list(initial)
            for at in range(budget):
                for v, value in enumerate(state):
                    if v not in code:
                        state[v] = int(bool(value))
                    elif value.bit_length() > 512:
                        return None
                key = tuple(state)
                prior = seen.get(key)
                if prior is not None:
                    result = _Orbit(prior, tuple(zeros))
                    break
                seen[key] = at
                zeros.append(not state[self.variable])
                one_pass(rows, state)
        self.last = initial, result
        return result


def _resident_orbit(support, mask):
    node = support.nodes.get(mask)
    return node is not None and node.distance + len(node.cycle.states) <= _RESIDENT_ORBIT_STATES


def _resident_zero(support, mask, variable):
    date = support.zeros.get((mask, variable), _UNKNOWN)
    if date is _UNKNOWN and _resident_orbit(support, mask):
        return support.first_zero(mask, variable)
    return date


@dataclass(frozen=True, slots=True)
class _ZeroMasks:
    masks: object
    bit: int

    def __len__(self):
        return len(self.masks)

    def __getitem__(self, position):
        return not self.masks[position] & self.bit

    def __iter__(self):
        return (not mask & self.bit for mask in self.masks)


@dataclass(frozen=True, slots=True)
class _Orbit:
    prefix: int
    zeros: tuple | _ZeroMasks

    @property
    def period(self):
        return len(self.zeros)-self.prefix

    def empty(self, tick):
        at = tick if tick < self.prefix else self.prefix+(tick-self.prefix) % self.period
        return self.zeros[at]

    def stride(self, base, increment, begin, end):
        if begin > end:
            return None
        if not increment:
            return begin if self.empty(base) else None
        first = None
        period = self.period
        divisor = gcd(period, increment)
        modulus = period//divisor
        inverse = pow(increment//divisor, -1, modulus) if modulus > 1 else 0
        cycle_begin = max(begin, _ceil(self.prefix-base, increment))
        for at, empty in enumerate(self.zeros):
            if not empty:
                continue
            if at < self.prefix:
                index, remainder = divmod(at-base, increment)
                if not remainder and begin <= index <= end:
                    first = index if first is None else min(first, index)
            else:
                residue = at-base
                if not residue % divisor:
                    index = cycle_begin+(residue//divisor*inverse-cycle_begin) % modulus
                    if index <= end and (first is None or index < first):
                        first = index
        return first


def _first_sample(ticks, wanted, horizon, lower, ceiling):
    if ceiling is None:
        right = min(horizon, lower+1)
        distance = 1
        while True:
            paid = ticks(right)
            if paid is None:
                return _UNKNOWN
            if paid >= wanted:
                break
            if right == horizon:
                return None
            lower = right
            distance *= 2
            right = min(horizon, right+distance)
    elif ceiling < wanted:
        return None
    else:
        right = horizon
    while lower+1 < right:
        middle = (lower+right)//2
        paid = ticks(middle)
        if paid is None:
            return _UNKNOWN
        if paid >= wanted:
            right = middle
        else:
            lower = middle
    return right


class _ClockQuery:
    __slots__ = ('observer', 'entry', 'last_at', 'last_ticks', 'quadratic')

    def __init__(self, observer, values):
        self.observer = observer
        self.entry = observer.entry(values)
        self.last_at, self.last_ticks = 0, 0
        self.quadratic = None

    def _quadratic(self):
        if self.quadratic is None:
            rows = self.observer.rows
            self.quadratic = (quadratic_clock(rows, self.entry, self.observer.variable)
                              if rows is not None else None) or False
        return self.quadratic

    def ticks(self, steps):
        if not steps:
            return 0
        if steps != self.last_at:
            self.last_at = steps
            self.last_ticks = self.observer.analysis.apply(self.entry, steps)[self.observer.variable]
        return self.last_ticks

    def _ray(self, wanted, horizon):
        rows = self.observer.rows
        if rows is None or len(rows) > 64 or len(self.entry) > 32:
            return None
        paid = self.observer.variable
        at, state = 0, self.entry
        for _ in range(6):
            if at >= horizon:
                return (state[paid] if wanted is None else None,)
            ray = affine_run(rows, state, horizon-at)
            if ray is None:
                output = list(state)
                one_pass(rows, output)
                state = tuple(output)
                at += 1
                if wanted is not None and state[paid] >= wanted:
                    return (at,)
                continue
            length, slope = ray
            rate = slope[paid]
            if wanted is not None and rate and wanted <= state[paid]+rate*length:
                return (at+_ceil(wanted-state[paid], rate),)
            at += length
            state = tuple(x+length*d for x, d in zip(state, slope))
        if at == horizon:
            return (state[paid] if wanted is None else None,)
        return None

    def bounded_ticks(self, steps):
        if steps == self.last_at:
            return self.last_ticks
        rows = self.observer.rows
        if rows is not None:
            # Every row with two targets can at most double the total mass.
            doubling = sum(len(targets) == 2 for _, _, targets in rows)
            if steps*doubling <= _MATERIALIZED_GROWTH:
                return self.ticks(steps)
            ray = self._ray(None, steps)
            if ray is not None:
                self.last_at, self.last_ticks = steps, ray[0]
                return ray[0]
            proof = self._quadratic()
            if proof:
                first, second = proof
                self.last_at = steps
                self.last_ticks = steps*first+steps*(steps-1)//2*second
                return self.last_ticks
        return None

    def first(self, wanted, horizon, *, lower=0, ceiling=None, bounded=False):
        if not wanted:
            return 0
        if not lower and horizon >= 64:
            ray = self._ray(wanted, horizon)
            if ray is not None:
                return ray[0]
        if bounded and (proof := self._quadratic()):
            first, second = proof
            if second:
                linear = 2*first-second
                date = (isqrt(linear*linear+8*second*wanted)-linear)//(2*second)
                if date*first+date*(date-1)//2*second < wanted:
                    date += 1
            elif first:
                date = _ceil(wanted, first)
            else:
                return None
            return date if date <= horizon else None
        if not lower and horizon >= 64 and ceiling is None:
            monitored = self.observer.threshold(self.entry, wanted, horizon)
            if monitored is not None:
                return monitored[0]
        ticks = self.bounded_ticks if bounded else self.ticks
        return _first_sample(ticks, wanted, horizon, lower, ceiling)

    def sampled(self, orbit, horizon):
        if not any(orbit.zeros):
            return None, True
        rows = self.observer.rows
        if rows is None or len(rows) > 96 or len(self.entry) > 40:
            return None
        budget = min(1024, 16384//max(1, len(rows)+len(self.entry)))
        if all(len(s) == 1 for s, _, _ in rows):
            return self._modular(orbit, horizon, budget)
        return self._periodic(orbit, horizon, budget)

    def _modular(self, orbit, horizon, budget, capture=False):
        paid = self.observer.variable
        cap, modulus = max(1, orbit.prefix), orbit.period
        capped = [min(cap, x) for x in self.entry]
        residue = [x % modulus for x in self.entry]
        rows = self.observer.rows
        initial = tuple(capped+residue)
        seen = {initial: 0} if capture else {initial}
        zeros = [orbit.empty(0)] if capture else None
        for at in range(1, min(horizon, budget)+1):
            for (source,), guards, targets in rows:
                amount = capped[source]
                if not amount or any(not capped[v] for v in guards):
                    continue
                reduced = residue[source]
                capped[source] = residue[source] = 0
                for v in targets:
                    capped[v] = min(cap, capped[v]+amount)
                    residue[v] = (residue[v]+reduced) % modulus
            tick = (capped[paid] if capped[paid] < orbit.prefix else
                    orbit.prefix+(residue[paid]-orbit.prefix) % modulus)
            key = tuple(capped+residue)
            if capture:
                prior = seen.get(key)
                if prior is not None:
                    return _Orbit(prior, tuple(zeros))
                seen[key] = at
                zeros.append(orbit.empty(tick))
            else:
                if orbit.empty(tick):
                    return at, False
                if key in seen:
                    return None, True
                seen.add(key)
        if capture:
            return None
        return (None, False) if horizon <= budget else None

    def observation_orbit(self, orbit):
        rows = self.observer.rows
        if rows is None or len(rows) > 96 or len(self.entry) > 40:
            return None
        budget = min(512, 16384//max(1, len(rows)+len(self.entry)))
        if all(len(s) == 1 for s, _, _ in rows):
            return self._modular(orbit, budget, budget, capture=True)
        paid = self.observer.variable
        sources = {v for s, _, _ in rows for v in s}
        guards = {v for _, g, _ in rows for v in g} - sources
        discarded = tuple(v for v in range(len(self.entry)) if v not in sources and v not in guards)
        state = list(self.entry)
        capped = residue = 0
        cap, modulus = orbit.prefix, orbit.period
        seen, zeros = {}, []
        for at in range(budget+1):
            if any(state[v].bit_length() > 512 for v in sources):
                return None
            key = (tuple(state[v] for v in sources), tuple(bool(state[v]) for v in guards),
                   capped, residue)
            prior = seen.get(key)
            if prior is not None:
                return _Orbit(prior, tuple(zeros))
            seen[key] = at
            tick = capped if capped < cap else cap+(residue-cap) % modulus
            zeros.append(orbit.empty(tick))
            for v in discarded:
                state[v] = 0
            for v in guards:
                state[v] = int(bool(state[v]))
            one_pass(rows, state)
            amount = state[paid]
            capped = min(cap, capped+amount)
            residue = (residue+amount) % modulus
        return None

    def _periodic(self, orbit, horizon, budget):
        paid = self.observer.variable
        rows = self.observer.rows
        sources = {v for s, _, _ in rows for v in s}
        flags = {v for _, g, _ in rows for v in g if v not in sources}
        exact, tests = tuple(sorted(sources)), tuple(sorted(flags))
        state = list(self.entry)
        at, rays, seen, samples = 0, 0, {}, []
        for _ in range(budget):
            tick = state[paid]
            if at and orbit.empty(tick):
                return at, False
            if at == horizon:
                return None, False
            large = any(state[v].bit_length() > 512 for v in exact)
            key = None if large else tuple(state[v] for v in exact)+tuple(bool(state[v]) for v in tests)
            previous = seen.get(key) if key is not None else None
            if previous is not None:
                begin, offset = previous
                period = at-begin
                delta = tick-samples[offset][1]
                first = None
                for phase, base in samples[offset:]:
                    if first is not None and phase >= first:
                        break
                    index = orbit.stride(base, delta, _ceil(at+1-phase, period), (horizon-phase)//period)
                    if index is not None:
                        date = phase+index*period
                        first = date if first is None else min(first, date)
                return first, first is None and not delta
            if rays < 8:
                rays += 1
                ray = affine_run(rows, state, horizon-at)
                if ray is not None:
                    length, slope = ray
                    hit = orbit.stride(tick, slope[paid], 1, length)
                    if hit is not None:
                        return at+hit, False
                    if at+length == horizon:
                        return None, False
                    state = [x+length*d for x, d in zip(state, slope)]
                    at += length
                    seen.clear()
                    samples.clear()
                    continue
            if key is None:
                return None
            seen[key] = at, len(samples)
            samples.append((at, tick))
            one_pass(rows, state)
            at += 1
        return None


class _ClockChain:
    __slots__ = ('clocks',)

    def __init__(self, clocks):
        self.clocks = clocks

    def bounded_ticks(self, steps):
        for clock in self.clocks:
            steps = clock.bounded_ticks(steps)
            if steps is None:
                return None
        return steps

    ticks = bounded_ticks

    def first(self, wanted, horizon, *, lower=0, ceiling=None, bounded=False):
        if not lower and ceiling is None:
            bounds = [horizon]
            for clock in self.clocks[:-1]:
                bound = clock.bounded_ticks(bounds[-1])
                if bound is None:
                    break
                if not bound:
                    return None
                bounds.append(bound)
            target = wanted
            for i in range(len(self.clocks)-1, -1, -1):
                known = i < len(bounds)
                # A finite inner search can find its exact threshold without
                # computing an outer endpoint. A miss on this search alone
                # says nothing about which inner passes the outer can reach.
                bound = bounds[i] if known else max(target, horizon)
                target = self.clocks[i].first(target, bound, bounded=True)
                if target is None and known:
                    return None
                if target is None or target is _UNKNOWN:
                    break
            else:
                return target
        return _first_sample(self.bounded_ticks, wanted, horizon, lower, ceiling)

    def sampled(self, orbit, horizon):
        for clock in reversed(self.clocks[1:]):
            orbit = clock.observation_orbit(orbit)
            if orbit is None:
                return None
        return self.clocks[0].sampled(orbit, horizon)


def _sample_nested(probe, outer, values, horizon):
    from hierarchy import _Block, _tape

    clocks = [outer]
    absorbing = False
    for _ in range(8):
        variable, entry = probe.variable, probe.entry(values)
        if probe.rows is not None:
            return _sample_observation(probe, _ClockChain(tuple(clocks)), values, horizon, absorbing)
        word = probe.analysis.parts[0].word
        tape = word._hierarchy
        if tape is None:
            tape = word._hierarchy = _tape(word.program)
        level = tape[0]
        if len(level.groups) == 1:
            group = level.groups[0]
        else:
            if level.additive >> variable & 1:
                return None, True
            group = next((group for group in level.groups if group.writes >> variable & 1), None)
            if group is None:
                return None, True
        if len(group.operations) == 1:
            operation = group.operations[0]
            if isinstance(operation, _Block):
                body = _Program.prepare(word.pool, ((0, row) for row in operation.rows))
                if variable not in body.indices:
                    return None, True
                sources = _mask({v for s, _, _ in operation.rows for v in s})
                if not sources >> variable & 1:
                    return None, True
                absorbing = not any(variable in targets for _, _, targets in operation.rows)
                values, probe = entry, body.observe(variable)
                continue
            # The timer exhausts or the guard cuts the only CALL. Its first
            # positive pass determines every later boundary in this scope.
            answer = probe.analysis.first_zero_until(entry, 1, variable)
            if answer.status != 'FOUND':
                return None, True
            first = _ClockChain(tuple(clocks)).first(1, horizon, bounded=True)
            return None if first is _UNKNOWN else (first, False)
        if len(group.activation) == 1:
            plan = _autonomous_plan(word, group)
            if plan is None or plan.clip is not None:
                return None
            if plan.consumed >> variable & 1:
                clocks.append(_ClockQuery(plan.paid, entry))
                values, probe = entry, plan.observe(variable)
                absorbing = not plan.produced >> variable & 1
                continue
            if not plan.controller_consumed >> variable & 1:
                return None, True
            absorbing = (plan.counter != variable and
                         not any(variable in targets for _, _, targets in (*plan.before, *plan.after)))
            values, probe = entry, plan.controller.observe(variable)
            continue
        if not group.activation:
            return None
        from hierarchy_siblings import _Independent, _sibling_plan

        plan = _sibling_plan(word, group)
        if plan is None:
            return None
        region = next((region for region in plan.regions if region.sources >> variable & 1), None)
        if region is not None:
            if not isinstance(region, _Independent):
                return None
            clocks.append(_ClockQuery(region.paid, entry))
            values, probe = entry, region.body.observe(variable)
            absorbing = not region.targets >> variable & 1
        elif plan.controller_sources >> variable & 1:
            values, probe = entry, plan.controller.observe(variable)
            absorbing = False
        else:
            return None, True
    return None


def _sample_observation(probe, clock, values, horizon, absorbing):
    if not horizon:
        return None, False
    if probe.rows is None:
        nested = _sample_nested(probe, clock, values, horizon)
        if nested is not None:
            return nested
    entry = probe.entry(values)
    bounded = horizon > _MATERIALIZED_GROWTH
    if absorbing:
        zero = probe.known_zero(entry, values)
        if zero is not None:
            if zero.status != 'FOUND':
                return None, True
            root = clock.first(zero.steps, horizon, bounded=bounded)
            return None if root is _UNKNOWN else (root, False)
    orbit = None if absorbing else probe.orbit(entry, values)
    if orbit is not None:
        result = clock.sampled(orbit, horizon)
        if result is not None:
            return result
    elif bounded and not absorbing:
        zero = probe.known_zero(entry, values)
        if zero is not None:
            if zero.status != 'FOUND':
                return None, True
            root = clock.first(zero.steps, horizon, bounded=True)
            if root is None:
                return None, False
            if root is not _UNKNOWN:
                actual = clock.bounded_ticks(root)
                if actual is not None and (actual == zero.steps or
                                           not probe.advance(entry, actual)[probe.variable]):
                    return root, False
    ticks = clock.bounded_ticks if bounded else clock.ticks
    limit = ticks(horizon)
    if limit is None:
        return None
    if not limit:
        return None, False
    prior, tick = 0, 0
    state = entry
    for _ in range(5):
        if orbit is None:
            zero = probe.analysis.first_zero_until(state, limit-tick, probe.variable)
            if zero.status != 'FOUND':
                return None, zero.status == 'NEVER' and not tick
            wanted = tick+zero.steps
        else:
            offset = orbit.stride(tick, 1, 1, limit-tick)
            if offset is None:
                return None, False
            wanted = tick+offset
        root = clock.first(wanted, horizon, lower=prior, ceiling=limit, bounded=bounded)
        if root is _UNKNOWN:
            return None
        actual = ticks(root)
        if actual is None:
            return None
        if absorbing or actual == wanted:
            return root, False
        if orbit is not None:
            if orbit.empty(actual):
                return root, False
        else:
            state = probe.advance(state, actual-tick)
            if not state[probe.variable]:
                return root, False
        if actual == limit:
            return None, False
        prior, tick = root, actual
    return None


@dataclass(slots=True)
class _Autonomous:
    controller: _Program
    body: _Program
    paid: _Observation
    paid_index: int
    writes: int
    consumed: int
    controller_consumed: int
    produced: int
    shared: int
    before: tuple
    after: tuple
    timer: int
    counter: int | None
    clip: int | None
    observations: dict = field(default_factory=dict)

    def observe(self, variable):
        if variable not in self.observations:
            result = self.body.observe(variable)
            if len(self.observations) < 8:
                self.observations[variable] = result
            return result
        return self.observations[variable]

    def _samples(self, clock, values, horizon, variable):
        return _sample_observation(self.observe(variable), clock, values, horizon,
                                   not self.produced >> variable & 1)

    def _cut(self, clock, values, horizon):
        if self.clip is None or not values[self.clip]:
            return None, None, True
        probe = self.observe(self.clip)
        entry = probe.entry(values)
        bounded = horizon > _MATERIALIZED_GROWTH
        answer = probe.known_zero(entry, values)
        limit = None
        if answer is None:
            limit = clock.bounded_ticks(horizon) if bounded else clock.ticks(horizon)
            if limit is None:
                return None
            answer = probe.analysis.first_zero_until(entry, limit, probe.variable)
        if answer.status != 'FOUND':
            return None, None, answer.status == 'NEVER'
        crossing = clock.first(answer.steps, horizon, ceiling=limit, bounded=bounded)
        if crossing is _UNKNOWN:
            return None
        return crossing, answer.steps if crossing is not None else None, False

    def _controller_zero(self, values, horizon, stop):
        index = self.controller.indices.get(stop)
        if index is None or self.controller.analysis.recipe._routes[index] is None:
            return None, True
        local = self.controller.entry(values)
        result = self.controller.analysis.first_zero_until(local, horizon, index)
        return ((result.steps, False) if result.status == 'FOUND' else (None, result.status == 'NEVER'))

    def _controlled(self, values, steps):
        output = list(values)
        local = self.controller.analysis.apply(self.controller.entry(values), steps)
        for i, v in enumerate(self.controller.coordinates):
            if v < len(values):
                output[v] = local[i]
        return output, local[self.paid_index]

    def _payload(self, original, output, ticks):
        if ticks:
            local = self.body.analysis.apply(self.body.entry(original), ticks)
            for i, v in enumerate(self.body.coordinates):
                if self.writes >> v & 1:
                    if self.shared >> v & 1:
                        output[v] += local[i]-original[v]
                    else:
                        output[v] = local[i]

    def _crossed(self, values, crossing, cutoff, *, payload):
        output, prior = self._controlled(values, crossing-1)
        one_pass(self.before, output)
        spent = cutoff-prior
        output[self.timer] -= spent
        if self.counter is not None:
            output[self.counter] += spent
        if payload:
            self._payload(values, output, cutoff)
        output[self.clip] = 0
        one_pass(self.after, output)
        return output

    def run(self, values, steps, stop, dates):
        child_stop = stop is not None and self.consumed >> stop & 1
        if dates and stop is not None and not child_stop and not self.controller_consumed >> stop & 1:
            return steps, False, True
        virtual_date, virtual_never = None, False
        if stop is not None and not child_stop:
            virtual_date, virtual_never = self._controller_zero(values, steps, stop)
            if dates and self.clip is None:
                return (virtual_date, True, False) if virtual_date is not None else (steps, False, virtual_never)
        clock = _ClockQuery(self.paid, values)
        cut = self._cut(clock, values, steps if virtual_date is None else virtual_date)
        if cut is None:
            return None
        crossing, cutoff, never_cut = cut
        prefix = steps if crossing is None else crossing-1
        actual, found, never = steps, False, False
        if stop is not None:
            if child_stop:
                if stop == self.clip:
                    date, proof = crossing, never_cut
                else:
                    sampled = self._samples(clock, values, prefix, stop)
                    if sampled is None:
                        return None
                    date, proof = sampled
                    if date is None and crossing is not None:
                        probe = self.observe(stop)
                        endpoint = probe.advance(probe.entry(values), cutoff)
                        if not endpoint[probe.variable]:
                            date = crossing
                if date is not None:
                    actual, found = date, True
                else:
                    never = proof and (never_cut or crossing is not None)
            else:
                date = virtual_date if virtual_date is not None and virtual_date <= prefix else None
                never = virtual_never and never_cut
                if date is not None:
                    actual, found = date, True
                elif crossing is not None:
                    at_cut = self._crossed(values, crossing, cutoff, payload=False)
                    if not at_cut[stop]:
                        actual, found = crossing, True
                    else:
                        date, never = self._controller_zero(at_cut, steps-crossing, stop)
                        if date is not None:
                            actual, found = crossing+date, True
        if not dates:
            if crossing is None or actual < crossing:
                output, ticks = self._controlled(values, actual)
                self._payload(values, output, ticks)
            else:
                output = self._crossed(values, crossing, cutoff, payload=True)
                if actual > crossing:
                    output, _ = self._controlled(output, actual-crossing)
            values[:] = output
        return actual, found, never and not found


def _prepare(word, group):
    if len(group.activation) != 1:
        return None
    at, call, _ = group.activation[0]
    if call.flat is not None and len(call.flat.rows) == 1:
        return None
    before = tuple(row for op in group.operations[:at] for row in op.rows)
    after = tuple(row for op in group.operations[at+1:] for row in op.rows)
    events = word.program[call.start+1:call.end-1]
    if len(before)+len(after)+len(events) > 256:
        return None
    parent_source = parent_read = parent_write = child_source = child_read = child_target = 0
    for s, g, t in before+after:
        parent_source |= _mask(s)
        parent_read |= _mask(s+g)
        parent_write |= _mask(s+t)
    parent_read |= 1 << call.timer
    parent_source |= 1 << call.timer
    parent_write |= (1 << call.timer) | (0 if call.counter is None else 1 << call.counter)
    guard = 0 if call.guard is None else 1 << call.guard
    parent_read |= guard
    for tag, row in events:
        if tag != 2:
            s, g, t = row
            child_source |= _mask(s)
            child_read |= _mask(s+g)
            child_target |= _mask(t)
    child_write = child_source | child_target
    if parent_write & child_read or parent_read & child_write & ~guard:
        return None
    if guard & child_write:
        # A mutable CALL guard can be observed by ordinary guards at their
        # original positions; the controller may not consume or refill it.
        if any(call.guard in s+t for s, _, t in before+after):
            return None
    paid = word.width
    targets = (paid,) if call.counter is None else (call.counter, paid)
    header = (call.timer,), () if call.guard is None else (call.guard,), targets
    controller = _Program.prepare(word.pool, ((0, row) for row in (*before, header, *after)))
    if call.flat is not None:
        analysis, mapping, indices = call.flat.prepare(word)
        body = _Program(analysis, mapping, indices)
    else:
        body = _Program.prepare(word.pool, events)
    return _Autonomous(controller, body, controller.observe(paid), controller.indices[paid],
                       child_write, child_source, parent_source, child_target, parent_write & child_write,
                       before, after, call.timer, call.counter,
                       call.guard if child_source & guard else None)


def _autonomous_plan(word, group):
    caches = getattr(word.pool, '_hierarchy_autonomous', None)
    if caches is None:
        caches = word.pool._hierarchy_autonomous = {}, set()
    cache, rejected = caches
    key = word, id(group)
    if key not in cache:
        if key in rejected or len(cache) >= 64:
            return None
        plan = _prepare(word, group)
        if plan is None:
            if len(rejected) < 128:
                rejected.add(key)
            return None
        cache[key] = plan
    return cache[key]


def run_autonomous_group(word, group, values, steps, stop, dates):
    if steps < 16 or word.width > 128 or not group.activation:
        return None
    if len(group.activation) != 1:
        from hierarchy_siblings import run_sibling_group

        return run_sibling_group(word, group, values, steps, stop, dates)
    plan = _autonomous_plan(word, group)
    return None if plan is None else plan.run(values, steps, stop, dates)


_REARMED_ROWS = 4096


def _active_rows(code, mask, active=None):
    for (required, source, outputs), row in code:
        if mask & required == required:
            if active is not None:
                active.append(row)
            mask = (mask ^ source) | outputs
    return mask


def _resident_cutoff(call, mask):
    if call.flat.prepared is None:
        return _UNKNOWN
    analysis, mapping, indices = call.flat.prepared
    route = analysis.recipe._routes[indices[call.guard]]
    if route is None:
        return None
    index, variable = route
    part = analysis.parts[index]
    prepared = part.word.prepared
    if prepared is None:
        return _UNKNOWN
    entry = sum(1 << i for i, v in enumerate(part.local_to_global) if mask >> mapping[v] & 1)
    return _resident_zero(prepared.support, entry, variable)


@dataclass(slots=True)
class _RearmedCut:
    call: object
    coordinates: tuple
    codes: tuple
    last: tuple | None = None

    def prepare(self, mask, journal):
        if self.last is not None and self.last[0] == mask:
            return self.last[1]
        from hierarchy import _Block

        call = self.call
        guard = 1 << call.guard
        before, body, after = self.codes
        active = []
        current = _active_rows(before, mask, active)
        phase = None
        if current & guard:
            limit = (_REARMED_ROWS-len(before)-len(after))//len(body)
            cutoff = _resident_cutoff(call, current)
            if cutoff is _UNKNOWN or cutoff and cutoff <= limit:
                for paid in range(1, (limit if cutoff is _UNKNOWN else cutoff)+1):
                    current = _active_rows(body, current, active)
                    if not current & guard:
                        end = _active_rows(after, current, active)
                        if end == mask:
                            forks = (sum(len(row[2]) == 2 for _, row in before+after)+
                                     paid*sum(len(row[2]) == 2 for _, row in body))
                            phase = paid, _Block(tuple(active)), forks
                        break
        if journal is not None:
            if self.last is not None and self.last[1] is not None:
                old = self.last[1][1]
                journal.retained -= old.__sizeof__()+old.rows.__sizeof__()+self.last[1].__sizeof__()
            if phase is not None:
                new = phase[1]
                journal.retained += new.__sizeof__()+new.rows.__sizeof__()+phase.__sizeof__()
            if self.last is None:
                journal.retained += 88
        self.last = mask, phase
        return phase

    def run(self, word, values, steps, stop, dates):
        call = self.call
        timer = values[call.timer]
        if timer < 8:
            return None
        mask = sum(1 << v for v in self.coordinates if values[v])
        phase = self.prepare(mask, word.pool._journal)
        if phase is None:
            return None
        paid, body, forks = phase
        elapsed = min(steps, timer//paid)
        if elapsed < 8:
            return None
        if not dates:
            if limit := _INTEGER_BITS.get():
                width = len(values)
                # Each active fan-out at most doubles the total mass. Include
                # disabled rows in the bound to cover original intermediates.
                worst = max(v.bit_length() for v in values)+(width-1).bit_length()+elapsed*forks
                if worst > min(limit, _AGGREGATE_BITS.get()//(width*width)):
                    return None

            try:
                body.run(word, values, elapsed, None, False)
            except RuntimeError as exc:
                if str(exc) != LIMIT_ERROR:
                    raise
                return None
        # Support repeats at every full payment. The only new zero at a
        # full root boundary can be the isolated timer on its last payment.
        payment = elapsed*paid
        values[call.timer] = remaining = timer-payment
        if call.counter is not None:
            values[call.counter] += payment
        found = stop == call.timer and not remaining
        if dates and not found and elapsed < steps:
            if remaining:
                # A short last payment ends before the certified first zero
                # of the guard. Replay only the masks at its original cuts.
                before, body, after = self.codes
                mask = _active_rows(before, mask)
                for _ in range(remaining):
                    mask = _active_rows(body, mask)
                mask = _active_rows(after, mask)
                elapsed += 1
                values[call.timer] = 0
                if call.counter is not None:
                    values[call.counter] += remaining
                found = stop == call.timer or stop in self.coordinates and not mask >> stop & 1
                remaining = 0
            for coordinate in self.coordinates:
                values[coordinate] = (mask >> coordinate) & 1
        return elapsed, found, not remaining


def _prepare_rearmed_cut(group, at, call):
    before = tuple(row for op in group.operations[:at] for row in op.rows)
    after = tuple(row for op in group.operations[at+1:] for row in op.rows)
    outer = before+after
    if not any(call.guard in row[2] for row in outer):
        return None
    body = call.flat.rows
    if len(outer)+len(body) > 256 or any(len(s) != 1 for s, _, _ in outer+body):
        return None
    if not any(call.guard in s for s, _, _ in body):
        return None
    for s, g, t in outer:
        if call.timer in s+g+t or call.counter in s+g+t:
            return None
    coordinates = tuple(sorted({v for s, g, t in outer+body for v in s+g+t}))
    codes = tuple(tuple(zip(mask_code(rows)[1], (row if not row[1] else (row[0], (), row[2]) for row in rows)))
                  for rows in (before, body, after))
    return _RearmedCut(call, coordinates, codes)


def run_rearmed_cut_group(word, group, values, steps, stop, dates):
    if len(group.activation) != 1 or word.width > 64:
        return None
    at, call, _ = group.activation[0]
    if call.flat is None or call.guard is None or not group.targets >> call.guard & 1:
        return None
    pool = word.pool
    journal = pool._journal
    plans = getattr(pool, '_hierarchy_rearmed_cut', None)
    if plans is None:
        plans = pool._hierarchy_rearmed_cut = {}
        if journal is not None:
            journal.retained += plans.__sizeof__()
    key = word, id(group)
    if key in plans:
        plan = plans[key]
    else:
        if len(plans) >= 32:
            return None
        plan = _prepare_rearmed_cut(group, at, call)
        before = plans.__sizeof__()
        plans[key] = plan
        if journal is not None:
            from d0_journal import runtime_bytes

            shared = (call, *call.flat.rows, *(row for i, op in enumerate(group.operations) if i != at for row in op.rows))
            journal.retained += plans.__sizeof__()-before+88+runtime_bytes(plan, shared)
    return None if plan is None else plan.run(word, values, steps, stop, dates)
