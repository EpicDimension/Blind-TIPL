"""Ordered autonomous sibling calls driven by a common flat controller."""

from dataclasses import dataclass, field

from hierarchy_clock import _ClockQuery, _Program, _mask, _sample_observation
from hierarchy_quota import quota_schedule
from l0_generic import one_pass


@dataclass(slots=True)
class _Independent:
    body: _Program
    paid: object
    index: int
    sources: int
    targets: int
    observations: dict = field(default_factory=dict)

    @property
    def writes(self):
        return self.sources | self.targets

    def date(self, values, steps, stop):
        probe = self.observations.get(stop)
        if probe is None:
            probe = self.body.observe(stop)
            if len(self.observations) < 8:
                self.observations[stop] = probe
        clock = _ClockQuery(self.paid, values)
        return _sample_observation(probe, clock, values, steps, not self.targets >> stop & 1)

    def apply(self, values, output, shared, controller, steps):
        ticks = controller[self.index]
        if ticks:
            entry = self.body.entry(values)
            result = self.body.analysis.apply(entry, ticks)
            _merge(self.body.coordinates, self.writes, shared, entry, result, output)
        return True


def _merge(coordinates, writes, shared, entry, result, output):
    for v, initial, final in zip(coordinates, entry, result):
        if writes >> v & 1:
            if shared >> v & 1:
                output[v] += final-initial
            else:
                output[v] = final


class _Ordered:
    __slots__ = ('pool', 'bodies', 'coordinates', 'sources', 'writes', 'inputs', 'guards',
                 'output_only', 'boolean', 'paid', 'rows', 'clock_coordinates', 'last',
                 'last_schedule', 'flat', 'expanded')

    def __init__(self, pool, bodies, sources, reads, targets, controller, rows, paid, events):
        self.pool, self.sources, self.writes = pool, sources, sources | targets
        self.coordinates = tuple(sorted({v for body in bodies for v in body.coordinates}))
        indices = {v: i for i, v in enumerate(self.coordinates)}
        self.bodies = tuple((body.analysis, tuple(indices[v] for v in body.coordinates)) for body in bodies)
        self.inputs = tuple(indices[v] for v in self.coordinates if sources >> v & 1)
        self.guards = tuple(indices[v] for v in self.coordinates if (reads & ~sources) >> v & 1)
        self.output_only = tuple(indices[v] for v in self.coordinates if (targets & ~sources) >> v & 1)
        self.boolean = all(body.analysis.recipe.d0_complete for body in bodies)
        self.clock_coordinates, self.rows, self.paid = _clock_slice(controller, rows, paid)
        self.last = self.last_schedule = None
        self.flat = (tuple(tuple(tuple(tuple(indices[v] for v in role) for role in row)
                                 for _, row in body) for body in events)
                     if not self.boolean and all(tag == 0 for body in events for tag, _ in body) else None)
        self.expanded = {}

    def schedule(self, values, steps):
        width = len(values)
        entry = tuple(values[v] if v < width else 0 for v in self.clock_coordinates)
        cached = self.last_schedule
        if cached is not None and steps <= cached[1] and entry == cached[0]:
            return cached[2]
        schedule = quota_schedule(self.rows, entry, self.paid, steps)
        if schedule is not None and all(x.bit_length() <= 512 for x in entry):
            prefix, cycle = schedule
            if (len(prefix)+len(cycle))*len(self.paid) <= 256:
                self.last_schedule = entry, steps, schedule
        return schedule

    @staticmethod
    def _phase(schedule, step):
        prefix, cycle = schedule
        return step if step < len(prefix) else len(prefix)+(step-len(prefix)) % len(cycle)

    @staticmethod
    def _quotas(schedule, phase):
        prefix, cycle = schedule
        return prefix[phase] if phase < len(prefix) else cycle[phase-len(prefix)]

    def _mask_step(self, mask, quotas):
        for (analysis, coordinates), amount in zip(self.bodies, quotas):
            if amount:
                local = sum(1 << i for i, v in enumerate(coordinates) if mask >> v & 1)
                following = analysis.mask_after(local, amount)
                mask ^= sum(1 << v for i, v in enumerate(coordinates) if (local ^ following) >> i & 1)
        return mask

    def _step(self, state, quotas):
        for i, ((analysis, coordinates), amount) in enumerate(zip(self.bodies, quotas)):
            if not amount:
                continue
            if self.flat is not None and amount <= 2:
                for _ in range(amount):
                    one_pass(self.flat[i], state)
            else:
                local = analysis.apply(tuple(state[v] for v in coordinates), amount)
                for v, value in zip(coordinates, local):
                    state[v] = value

    def _run_phases(self, state, schedule, begin, end):
        for at in range(begin, end):
            self._step(state, self._quotas(schedule, self._phase(schedule, at)))

    def _mask_orbit(self, initial, schedule, steps, stop):
        mask = initial
        seen = {}
        budget = min(512, 16384//max(1, len(self.coordinates)*len(self.bodies)))
        for at in range(min(steps, budget)+1):
            if at and stop is not None and not mask >> stop & 1:
                return at, None
            if at == steps:
                return None, None
            phase = self._phase(schedule, at)
            key = phase, mask
            prior = seen.get(key)
            if prior is not None:
                return None, (prior, at-prior, mask)
            seen[key] = at
            mask = self._mask_step(mask, self._quotas(schedule, phase))
        return None

    def _cycle_matrix(self, mask, schedule, begin, period):
        quotas = tuple(self._quotas(schedule, self._phase(schedule, at)) for at in range(begin, begin+period))
        key = mask, quotas
        if self.last is not None and self.last[0] == key:
            return self.last[1]
        # On a support face every branch throughout the period is fixed.
        # Perturb each positive input without leaving that face.
        width = len(self.coordinates)
        unit = tuple(int(bool(mask >> v & 1)) for v in range(width))
        baseline = list(unit)
        for amounts in quotas:
            self._step(baseline, amounts)
        columns = []
        for v, value in enumerate(unit):
            if not value:
                columns.append((0,)*width)
                continue
            state = list(unit)
            state[v] += 1
            for amounts in quotas:
                self._step(state, amounts)
            columns.append(tuple(a-b for a, b in zip(state, baseline)))
        matrix = self.pool._matrix(tuple(zip(*columns)))
        if period <= 64 and matrix.maximum.bit_length() <= 4096:
            self.last = key, matrix
        return matrix

    def _boolean_apply(self, entry, schedule, steps):
        initial = sum(1 << v for v, value in enumerate(entry) if value)
        orbit = self._mask_orbit(initial, schedule, steps, None)
        if orbit is None:
            return None
        state = list(entry)
        cycle = orbit[1]
        if cycle is None:
            self._run_phases(state, schedule, 0, steps)
            return state
        begin, period, mask = cycle
        rounds, tail = divmod(steps-begin, period)
        self._run_phases(state, schedule, 0, begin)
        if rounds == 1:
            self._run_phases(state, schedule, begin, begin+period)
        else:
            matrix = self._cycle_matrix(mask, schedule, begin, period)
            state = list(matrix.apply(tuple(state), rounds))
        self._run_phases(state, schedule, begin, begin+tail)
        return state

    def _numeric(self, entry, schedule, steps, stop, budget=256):
        state = list(entry)
        seen = {}
        budget = min(budget, 8192//max(1, len(state)*len(self.bodies)))
        for at in range(min(steps, budget)+1):
            if at and stop is not None and not state[stop]:
                return at, None
            if at == steps:
                return None, state
            phase = self._phase(schedule, at)
            if any(state[v].bit_length() > 1024 for v in self.inputs):
                return None
            key = phase, tuple(state[v] for v in self.inputs), tuple(bool(state[v]) for v in self.guards)
            prior = seen.get(key)
            if prior is not None:
                if stop is not None:
                    return None, state
                begin, old = prior
                repeats, tail = divmod(steps-at, at-begin)
                for v, initial in zip(self.output_only, old):
                    state[v] += repeats*(state[v]-initial)
                self._run_phases(state, schedule, at, at+tail)
                return None, state
            seen[key] = at, tuple(state[v] for v in self.output_only) if stop is None else ()
            self._step(state, self._quotas(schedule, phase))
            if stop is not None:
                for v in self.output_only:
                    state[v] = int(bool(state[v]))
        return None

    def _mixed(self, entry, schedule, steps, stop):
        if steps >= 64 and self.flat is not None:
            prefix, cycle = schedule
            if (len(prefix)+len(cycle) <= 4 and all(entry[v] <= 16 for v in self.inputs) and
                    all(amount <= 2 for quotas in (*prefix, *cycle) for amount in quotas)):
                result = self._numeric(entry, schedule, steps, stop, 4)
                if result is not None:
                    return result
            result = self._macro(entry, schedule, steps, stop)
            if result is not None:
                return result
        return self._numeric(entry, schedule, steps, stop)

    def _macro(self, entry, schedule, steps, stop):
        prefix, cycle = schedule
        if self.flat is None or not cycle:
            return None
        rounds, tail = divmod(steps-len(prefix), len(cycle))
        if rounds < 2 or any(amount > 256 for quotas in prefix for amount in quotas):
            return None
        key = cycle, stop
        compiled = self.expanded.get(key)
        if compiled is None:
            cost = sum(len(body)*amount for quotas in cycle for body, amount in zip(self.flat, quotas))
            monitored = stop is not None and len(cycle) > 1
            if cost+3*len(cycle)*monitored > 256:
                return None
            if not cost:
                compiled = None, None
            else:
                rows = []
                alive = len(entry)
                for quotas in cycle:
                    for body, amount in zip(self.flat, quotas):
                        rows.extend(body*amount)
                    if monitored:
                        # Once zero, this flag stays zero across root boundaries.
                        rows.extend((((alive,), (stop,), (alive+1,)), ((alive,), (), ()),
                                     ((alive+1,), (), (alive,))))
                program = _Program.prepare(self.pool, ((0, row) for row in rows))
                observed = alive if monitored else stop
                index = program.indices.get(observed)
                probe = (None if index is None or program.analysis.recipe._routes[index] is None
                         else program.observe(observed))
                compiled = program, probe
            if len(self.expanded) < 8:
                self.expanded[key] = compiled
        program, probe = compiled
        state = list(entry)
        for at, quotas in enumerate(prefix, 1):
            self._step(state, quotas)
            if stop is not None and not state[stop]:
                return at, None
        if program is None:
            return None, state
        if stop is None:
            output = program.analysis.apply(program.entry(state), rounds)
            for v, value in zip(program.coordinates, output):
                state[v] = value
            for quotas in cycle[:tail]:
                self._step(state, quotas)
            return None, state
        if probe is None:
            return None, state

        local = probe.entry((*state, 1, 0))
        date = probe.analysis.first_zero_until(local, rounds, probe.variable)
        hit = date.status == 'FOUND'
        if hit and len(cycle) == 1:
            return len(prefix)+date.steps, None
        if not hit and not tail:
            return None, state
        before = date.steps-1 if hit else rounds
        if before:
            for v, value in zip(probe.coordinates, probe.advance(local, before)):
                if v < len(state):
                    state[v] = value
        at = len(prefix)+before*len(cycle)
        for offset, quotas in enumerate(cycle if hit else cycle[:tail], 1):
            self._step(state, quotas)
            if not state[stop]:
                return at+offset, None
        return None if hit else (None, state)

    def date(self, values, steps, stop):
        schedule = self.schedule(values, steps)
        if schedule is None:
            return None
        entry = tuple(values[v] for v in self.coordinates)
        variable = self.coordinates.index(stop)
        if self.boolean:
            mask = sum(1 << v for v, value in enumerate(entry) if value)
            result = self._mask_orbit(mask, schedule, steps, variable)
        else:
            result = self._mixed(entry, schedule, steps, variable)
        return None if result is None else (result[0], False)

    def apply(self, values, output, shared, controller, steps):
        schedule = self.schedule(values, steps)
        if schedule is None:
            return False
        entry = tuple(values[v] for v in self.coordinates)
        if self.boolean:
            result = self._boolean_apply(entry, schedule, steps)
        else:
            result = self._mixed(entry, schedule, steps, None)
            result = None if result is None else result[1]
        if result is None:
            return False
        _merge(self.coordinates, self.writes, shared, entry, result, output)
        return True


def _clock_slice(controller, rows, paid):
    # Retain writes to a live coordinate and their inputs to a fixed point.
    # Remove all unrelated growing reservoirs before looking for the schedule.
    live = _mask(paid)
    links = tuple((_mask(s+t), _mask(s+g)) for s, g, t in rows)
    while True:
        following = live
        for writes, reads in links:
            if writes & following:
                following |= reads
        if following == live:
            break
        live = following
    used = tuple(v for v in range(len(controller.coordinates)) if live >> v & 1)
    indices = {v: i for i, v in enumerate(used)}
    projected = tuple((tuple(indices[v] for v in s), tuple(indices[v] for v in g),
                       tuple(indices[v] for v in t if v in indices))
                      for (s, g, t), (writes, _) in zip(rows, links) if writes & live)
    # Private payments never affect this controller and enter at zero.
    coordinates = tuple(controller.coordinates[v] for v in used)
    return coordinates, projected, tuple(indices[v] for v in paid)


@dataclass(slots=True)
class _Siblings:
    controller: _Program
    controller_sources: int
    regions: tuple
    shared: int

    def run(self, values, steps, stop, dates):
        found = False
        never = False
        actual = steps
        if stop is not None:
            region = next((region for region in self.regions if region.sources >> stop & 1), None)
            if region is not None:
                date = region.date(values, steps, stop)
                if date is None:
                    return None
                first, never = date
            elif self.controller_sources >> stop & 1:
                local = self.controller.entry(values)
                zero = self.controller.analysis.first_zero_until(local, steps, self.controller.indices[stop])
                first = zero.steps if zero.status == 'FOUND' else None
                never = zero.status == 'NEVER'
            else:
                first, never = None, True
            if first is not None:
                actual, found = first, True
        if not dates:
            output = list(values)
            state = self.controller.analysis.apply(self.controller.entry(values), actual)
            for v, value in zip(self.controller.coordinates, state):
                if v < len(values):
                    output[v] = value
            for region in self.regions:
                if not region.apply(values, output, self.shared, state, actual):
                    return None
            values[:] = output
        return actual, found, never


def _ports(events):
    sources = guards = targets = 0
    for tag, row in events:
        if tag != 2:
            s, g, t = row
            sources |= _mask(s)
            guards |= _mask(g)
            targets |= _mask(t)
    return sources, sources | guards, targets


def _clusters(ports):
    clusters = []
    for i, (source, read, target) in enumerate(ports):
        # Linked payloads keep their original PC order, even when some
        # contain the same word. Independent clusters may commute.
        writes = source | target
        connected = [j for j, (_, a, b) in enumerate(clusters) if writes & a or read & b]
        members = [i]
        for j in reversed(connected):
            earlier, a, b = clusters.pop(j)
            members.extend(earlier)
            read |= a
            writes |= b
        clusters.append((tuple(sorted(members)), read, writes))
    return tuple(indices for indices, _, _ in clusters)


def _prepare(word, group):
    calls = group.activation
    if len(calls) > 16:
        return None
    operations = {at: i for i, (at, _, _) in enumerate(calls)}
    ordinary = tuple(row for at, op in enumerate(group.operations) if at not in operations for row in op.rows)
    bodies = tuple(word.program[call.start+1:call.end-1] for _, call, _ in calls)
    if len(ordinary)+sum(map(len, bodies)) > 256:
        return None
    ports = tuple(_ports(events) for events in bodies)
    headers = tuple(((call.timer,), () if call.guard is None else (call.guard,),
                     () if call.counter is None else (call.counter,)) for _, call, _ in calls)
    control_source, control_read, control_target = _ports((0, row) for row in (*ordinary, *headers))
    control_write = control_source | control_target
    if any(control_write & read or control_read & (source | target) for source, read, target in ports):
        return None
    clusters = _clusters(ports)
    paid = [None]*len(calls)
    specs = []
    next_slot = word.width
    seen_writes, shared = control_write, 0
    for members in clusters:
        first = members[0]
        identical = all(bodies[i] == bodies[first] for i in members)
        if identical:
            specs.append(((first,), True))
            for i in members:
                paid[i] = next_slot
            next_slot += 1
        else:
            touched = 0
            for i in members:
                _, read, target = ports[i]
                touched |= read | target
                paid[i] = next_slot
                next_slot += 1
            if touched.bit_count() > 20:
                return None
            specs.append((members, False))
        writes = 0
        for i in members:
            source, _, target = ports[i]
            writes |= source | target
        shared |= writes & seen_writes
        seen_writes |= writes
    rows = []
    for at, op in enumerate(group.operations):
        i = operations.get(at)
        if i is None:
            rows.extend(op.rows)
        else:
            s, g, t = headers[i]
            rows.append((s, g, (*t, paid[i])))
    controller = _Program.prepare(word.pool, ((0, row) for row in rows))
    indices = controller.indices
    local_rows = tuple(tuple(tuple(indices[v] for v in role) for role in row) for row in rows)
    regions = []
    for members, identical in specs:
        prepared = []
        sources = reads = targets = 0
        for i in members:
            source, read, target = ports[i]
            sources |= source
            reads |= read
            targets |= target
            call = calls[i][1]
            if call.flat is None:
                prepared.append(_Program.prepare(word.pool, bodies[i]))
            else:
                analysis, coordinates, mapping = call.flat.prepare(word)
                prepared.append(_Program(analysis, coordinates, mapping))
        if identical:
            slot = paid[members[0]]
            regions.append(_Independent(prepared[0], controller.observe(slot), indices[slot], sources, targets))
        else:
            slots = tuple(indices[paid[i]] for i in members)
            regions.append(_Ordered(word.pool, prepared, sources, reads, targets, controller, local_rows, slots,
                                    tuple(bodies[i] for i in members)))
    return _Siblings(controller, control_source, tuple(regions), shared)


def _sibling_plan(word, group):
    caches = getattr(word.pool, '_hierarchy_siblings', None)
    if caches is None:
        caches = word.pool._hierarchy_siblings = {}, set()
    cache, rejected = caches
    key = word, id(group)
    if key not in cache:
        if key in rejected or len(cache) >= 48:
            return None
        plan = _prepare(word, group)
        if plan is None:
            if len(rejected) < 96:
                rejected.add(key)
            return None
        cache[key] = plan
    return cache[key]


def run_sibling_group(word, group, values, steps, stop, dates):
    plan = _sibling_plan(word, group)
    return None if plan is None else plan.run(values, steps, stop, dates)
