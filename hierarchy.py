"""Finite execution of PID call words on an iterative event tape."""

from collections import OrderedDict
from dataclasses import dataclass, field
from math import gcd

from hierarchy_clock import run_autonomous_group, run_rearmed_cut_group
from hierarchy_feedback import run_feedback_group
from hierarchy_feedback_ray import FeedbackPrefix
from hierarchy_lower import run_bounded_group
from hierarchy_payments import run as run_ordered_payments
from l0_generic import Result, one_pass
from l0_projection import mask_code, observation


_WAIT_CALLED, _WAIT_PENDING, _WAIT_READY = -1, 1, 5
_WAIT_MIN = 256
_CHILD_LINK_EVENTS = 64


def _bits(mask):
    while mask:
        bit = mask & -mask
        yield bit.bit_length()-1
        mask ^= bit


def _mask(coordinates):
    return sum(1 << v for v in coordinates)


def _support_date(part, values, steps, variable):
    word = part.word
    if steps < 16 or word.width < 17 or word.width*len(word.program) > 16384:
        return None

    pool = word.pool
    cache = getattr(pool, '_hierarchy_guard_observations', None)
    if cache is None:
        cache = pool._hierarchy_guard_observations = {}
    key = word, variable
    if key not in cache and len(cache) < 64:
        if word._mask_code is None:
            word._mask_code = mask_code(word.program)
        query = observation(word._mask_code[1], 0, variable, word.width)
        record = cache[key] = (query, tuple((v, 1 << v) for v in _bits(query.live))) if query else None
        if (journal := pool._journal) is not None:
            from d0_journal import runtime_bytes
            journal.retained += 88+runtime_bytes(record, (word, pool, word._mask_code[1]))
    plan = cache.get(key)
    if plan is None:
        return None
    query, inputs = plan
    mapping = part.local_to_global
    guide = query.guide(sum(bit for v, bit in inputs if values[mapping[v]]))
    if guide is None:
        return None
    prefix, period, initial, cycle = guide
    empty = ((1 << prefix)-1) ^ initial
    offset = 0
    if not empty:
        empty = ((1 << period)-1) ^ cycle
        offset = prefix
    if not empty:
        return steps, False, True
    date = offset+(empty & -empty).bit_length()-1
    return (date, True, False) if date <= steps else (steps, False, False)


@dataclass(slots=True)
class _Block:
    rows: tuple
    prepared: object = None
    direct: int | None = None
    linear: object = 0

    def prepare(self, word, linked=None):
        if self.prepared is None:
            from components import Analysis, _body_recipe, _child_link, _normalize

            pool = word.pool
            if linked is not None:
                parent, ordinal, embedding = linked
                recipe, local = _child_link(parent, ordinal)
                mapping = tuple(embedding[v] for v in local)
            elif self.direct is None:
                events, mapping = _normalize((0, row) for row in self.rows)
                recipe = _body_recipe(pool, events, len(mapping), flat=True)
            else:
                recipe, mapping = _child_link(word, self.direct)
            analysis = Analysis(pool, recipe)
            self.prepared = analysis, mapping, {v: i for i, v in enumerate(mapping)}
        return self.prepared

    def once(self, word, values):
        linear = self.linear
        if isinstance(linear, int):
            if linear < 64:
                self.linear = linear+1
                return one_pass(self.rows, values)
            linear = self.linear = self._one_pass_matrix(word)
        if linear is None:
            return one_pass(self.rows, values)
        kernel, active, erased = linear
        local = tuple(map(values.__getitem__, active))
        output = kernel.dot(local)
        acted = local != output
        if acted:
            for v, value in zip(active, output):
                values[v] = value
        for v in erased:
            acted |= bool(values[v])
            values[v] = 0
        return acted

    def _one_pass_matrix(self, word):
        touched, maximum = set(), min(8, len(self.rows)//16)
        for sources, guards, targets in self.rows:
            if len(sources) != 1 or guards:
                return None
            touched.update(sources+targets)
            if len(touched) > maximum:
                return None
        from components import _normalize, intern_word

        events, mapping = _normalize((0, row) for row in self.rows)
        program = tuple(row for _, row in events)
        model = intern_word(word.pool, 6, len(mapping), program).prepare()
        active = tuple(mapping[v] for v in model.active)
        erased = tuple(v for v in mapping if v not in active)
        return model.kernel, active, erased

    @staticmethod
    def _date(analysis, local, steps, stop):
        route = None if stop is None else analysis.recipe._routes[stop]
        if route is None:
            return steps, False, True
        part = analysis.parts[route[0]]
        if part.family == 'D0' and (part.word.width > 6 or len(part.word.program) > 8):
            proof = _support_date(part, local, steps, route[1])
            if proof is not None:
                return proof
        elif part.supported:
            date = analysis._first_zero(local, stop)
            return (date, True, False) if date is not None and date <= steps else (steps, False, date is None)
        result = analysis.first_zero_until(local, steps, stop)
        return ((result.steps, True, False) if result.status == 'FOUND' else
                (steps, False, result.status == 'NEVER'))

    def endpoint(self, word, values, steps, guard, stop):
        if len(self.rows) == 1:
            sources, guards, _ = self.rows[0]
            return (stop in sources and all(values[v] for v in guards) and
                    values[stop] == min(values[v] for v in sources))
        analysis, mapping, indices = self.prepare(word)
        variable = indices.get(stop)
        route = None if variable is None else analysis.recipe._routes[variable]
        if route is None:
            return False
        part = analysis.parts[route[0]]
        if guard != stop and part.family != 'D0' and (steps < 64 or len(part.local_to_global) == len(mapping)):
            return None
        local = tuple(map(values.__getitem__, mapping))
        if guard is not None:
            steps, found, _ = self._date(analysis, local, steps, indices.get(guard))
            if guard == stop:
                return found
        if part.family != 'D0':
            entry = tuple(local[v] for v in part.local_to_global)
            output = (part.solver()._apply(entry, steps) if part.supported else
                      part.word.generic().evaluate(entry, steps).values)
            return not output[route[1]]
        mask = sum(1 << i for i, v in enumerate(part.local_to_global) if local[v])
        if steps <= 16:
            body = part.word
            if body._mask_code is None:
                body._mask_code = mask_code(body.program)
            code = body._mask_code[1]
            for _ in range(steps):
                for required, source, targets in code:
                    if mask & required == required:
                        mask = (mask ^ source) | targets
            return not mask >> route[1] & 1
        return not part.prepare().mask_after(mask, steps) >> route[1] & 1

    def sampled(self, word, values, clock, horizon, stop):
        limit = clock.at(horizon)
        if not limit:
            return None
        analysis, mapping, indices = self.prepare(word)
        variable = indices.get(stop)
        route = None if variable is None else analysis.recipe._routes[variable]
        if route is None:
            return None
        part = analysis.parts[route[0]]
        local = tuple(map(values.__getitem__, mapping))
        if clock.quantum == 1 and clock.base <= 1:
            date, found, _ = self._date(analysis, local, limit, variable)
            return clock.first(date) if found else None
        if part.family != 'D0':
            plan = part.word.generic()
            if route[1] not in plan.consumed:
                return None
            if not plan._phase_admitted(limit):
                return NotImplemented
            entry = tuple(local[v] for v in part.local_to_global)
            proof = plan._probe_phase(entry, limit, route[1], True)
            if not proof.complete:
                return NotImplemented
            if proof.status != 'FOUND':
                return None
            root = clock.first(proof.steps)
            return root if root is not None and clock.at(root) == proof.steps else NotImplemented
        mask = sum(1 << i for i, v in enumerate(part.local_to_global) if local[v])
        solver = part.prepare()
        variable_bit = 1 << route[1]
        if not clock.quantum:
            return clock.start if not solver.mask_after(mask, limit) & variable_bit else None
        trajectory = solver.trajectory(mask)
        quantum = clock.quantum
        for at, state in enumerate(trajectory.prefix):
            if at >= limit:
                break
            offset = at-clock.base
            if at and offset >= 0 and not offset % quantum and not state & variable_bit:
                return clock.start+offset//quantum
        period = len(trajectory.cycle)
        divisor = gcd(quantum, period)
        modulus = period//divisor
        inverse = pow(quantum//divisor, -1, modulus) if modulus > 1 else 0
        first = None
        for index, state in enumerate(trajectory.cycle):
            if state & variable_bit:
                continue
            offset = len(trajectory.prefix)+(index-trajectory.phase) % period-clock.base
            if offset % divisor:
                continue
            least = max(int(not clock.base), _ceil(offset, quantum))
            residue = offset//divisor*inverse % modulus
            relative = least+(residue-least) % modulus
            root = clock.start+relative
            if clock.base+relative*quantum < limit and (first is None or root < first):
                first = root
        if first is not None:
            return first
        return clock.first(limit) if not trajectory.mask_after(limit) & variable_bit else None

    def run(self, word, values, steps, stop, dates):
        if steps == 1 or len(self.rows) == 1:
            one_pass(self.rows, values)
            if stop is not None and not values[stop]:
                return 1, True, False
            # A single ordinary instruction is idempotent: a source is
            # exhausted after its first nonzero transfer.
            return steps, False, stop is not None and len(self.rows) == 1
        analysis, mapping, indices = self.prepare(word)
        local = tuple(map(values.__getitem__, mapping))
        local_stop = indices.get(stop)
        if dates:
            return self._date(analysis, local, steps, local_stop)
        if local_stop is not None and analysis.recipe._routes[local_stop] is not None:
            result = analysis.evaluate(local, steps, stop_variable=local_stop)
            output, elapsed, found = result.values, result.steps, result.terminated
        else:
            output, elapsed, found = analysis.apply(local, steps), steps, False
        for i, v in enumerate(mapping):
            if analysis.recipe._routes[i] is not None:
                values[v] = output[i]
        return elapsed, found, stop is not None and (local_stop is None or analysis.recipe._routes[local_stop] is None)


@dataclass(slots=True)
class _Idle(_Block):
    probe: _Block | None = None
    failed_mask: int | None = None

    def before_activation(self, word, operations, values, horizon):
        marker = len(values)
        if self.probe is None:
            rows = []
            for op in operations:
                if isinstance(op, _Block):
                    rows.extend(op.rows)
                else:
                    guards = (op.timer,) if op.guard is None else tuple(sorted((op.timer, op.guard)))
                    rows.append(((marker,), guards, ()))
            self.probe = _Block(tuple(rows))
        analysis, mapping, indices = self.probe.prepare(word)
        local = tuple(1 if v == marker else values[v] for v in mapping)
        stop = indices[marker]
        index, variable = analysis.recipe._routes[stop]
        part = analysis.parts[index]
        body = part.word
        entry = tuple(local[v] for v in part.local_to_global)
        if part.family == 'D0':
            from components import _d0_walk

            if body._mask_code is None:
                body._mask_code = mask_code(body.program)
            code = body._mask_code[1]
            budget = min(horizon, max(1, 4096//len(code)))
            mask = sum(1 << v for v, value in enumerate(entry) if value)
            if budget < horizon:
                if self.failed_mask == mask:
                    return 0, False
                proof = _support_date(part, local, horizon, variable)
                if proof is not None:
                    elapsed, found, never = proof
                    return (elapsed-1 if found else elapsed), never
            status, elapsed, _ = _d0_walk(code, mask, budget, 1 << variable)
            if status == 'FOUND':
                return elapsed-1, False
            if status == 'NEVER':
                return horizon, True
            if elapsed == horizon:
                return horizon, False
            self.failed_mask = mask
            return 0, False

        from l0_dynamic import DynamicLimits, advance

        if body.width > 32 or len(body.program) > 64:
            return 0, False
        result = advance(body.program, entry, horizon, variable, date_only=True, limits=DynamicLimits(work=16384))
        if result.status == 'FOUND':
            return result.steps-1, False
        if result.status == 'NEVER':
            return horizon, True
        return (result.steps if result.stats.get('jumped_passes') else 0), False


@dataclass(slots=True)
class _Call:
    timer: int
    guard: int | None
    counter: int | None
    body: int
    stopping: int | None
    flat: _Block | None
    start: int
    end: int
    ordinal: int
    direct: bool
    scope: object = field(default=None, repr=False, compare=False)

    def child_scope(self, word, scope):
        if self.scope is not None:
            return self.scope or None
        if scope is None and not self.direct:
            return None
        from components import _child_link

        parent, embedding = (word, None) if scope is None else scope
        if (self.end-self.start-2 > _CHILD_LINK_EVENTS and
                (parent, self.ordinal) not in parent.pool._child_plans):
            return None
        recipe, mapping = _child_link(parent, self.ordinal)
        if len(recipe.parts) != 1 or not recipe.parts[0].word.calls:
            self.scope = False
            return None
        part = recipe.parts[0]
        physical = (tuple(mapping[v] for v in part.local_to_global) if embedding is None else
                    tuple(embedding[mapping[v]] for v in part.local_to_global))
        self.scope = part.word, physical
        return self.scope


@dataclass(frozen=True, slots=True)
class _Recharge:
    budget: int
    unit: int
    scratch: int
    call: _Call


def _ceil(value, divisor):
    return -(-value//divisor)


@dataclass(frozen=True, slots=True)
class _Clock:
    quantum: int
    cap: int | None
    start: int = 0
    base: int = 0

    def at(self, steps):
        relative = steps-self.start
        if relative < 0:
            return 0
        if (self.cap is not None and self.quantum and
                relative >= _ceil(self.cap-self.base, self.quantum)):
            return self.cap
        return self.base+relative*self.quantum

    def first(self, amount):
        if not amount:
            return 0
        if self.cap is not None and amount > self.cap:
            return None
        if amount <= self.base:
            return self.start
        return self.start+_ceil(amount-self.base, self.quantum) if self.quantum else None

    def limited(self, cap):
        cap = min(self.cap, cap)
        base = min(self.base, cap)
        return _Clock(min(self.quantum, cap-base), cap, self.start, base)

    def after(self, slope, offset, cap):
        start = self.first(1)
        if start is None:
            return _Clock(0, 0)
        base = min(cap, slope*self.at(start)+offset)
        if self.cap is not None:
            cap = min(cap, slope*self.cap+offset)
        if not slope:
            return _Clock(0, base, start, base)
        if base >= cap or self.quantum >= _ceil(cap-base, slope):
            quantum = cap-base
        else:
            quantum = self.quantum*slope
        return _Clock(quantum, cap, start, base)


def _recharge_clocks(proof, values, clock):
    call = proof.call
    budget, unit = values[proof.budget], values[proof.unit]
    timer, scratch = values[call.timer], values[proof.scratch]
    load, quantum = min(budget, unit), unit+scratch
    debit = clock.after(quantum, load-quantum, budget)
    available = clock.after(quantum, timer+load-quantum, timer+budget)
    paid = available
    guard = call.guard
    if guard == proof.budget:
        allowed = budget-load-1
        paid = available.limited(timer+load+(allowed//quantum)*quantum if allowed >= 0 and quantum else
                                 timer+load if allowed >= 0 else 0)
    elif guard == proof.unit:
        if unit == load:
            activation = clock.first(2+(budget-load)//quantum) if quantum else None
            cap = timer+budget
            paid = _Clock(0, cap, activation, cap) if activation is not None else available.limited(0)
    elif guard == proof.scratch:
        if not load+scratch:
            paid = available.limited(0)
    elif guard is not None and not values[guard]:
        paid = available.limited(0)
    return debit, available, paid


def _recharge_run(proof, tape, word, values, steps, stop, dates):
    clock = _Clock(1, None)
    schedule, first, leaf = [], None, None
    while True:
        call = proof.call
        debit, available, paid = _recharge_clocks(proof, values, clock)
        guard = call.guard
        if (guard is not None and guard not in (proof.budget, proof.unit, proof.scratch) and
                call.stopping is not None and paid.at(steps)):
            if call.flat is None:
                return None
            analysis, mapping, indices = call.flat.prepare(word)
            local = tuple(map(values.__getitem__, mapping))
            date, found, _ = call.flat._date(analysis, local, paid.at(steps), indices.get(guard))
            if found:
                paid = paid.limited(date)
                if stop == guard:
                    first = paid.first(date)
        if stop == proof.budget:
            first = debit.first(values[proof.budget])
        elif stop == proof.scratch:
            first = clock.first(1)
        elif stop == call.timer:
            at = clock.first(1)
            if at is not None and guard == proof.unit and not paid.at(at):
                at = paid.first(1)
            if at is not None and available.at(at) == paid.at(at):
                first = at
        schedule.append((proof, clock, debit, paid))
        clock = paid
        if not clock.at(steps):
            break
        if call.flat is not None:
            leaf = call.flat
            break
        groups = tape[call.body].groups
        if len(groups) != 1 or groups[0].recharge is None:
            return None
        proof = groups[0].recharge
    if first is not None and first > steps:
        first = None
    if leaf is not None and first is None and stop is not None:
        first = leaf.sampled(word, values, clock, steps, stop)
        if first is NotImplemented:
            return None
    actual = steps if first is None else first
    if not dates:
        for current, entry, debit, paid in schedule:
            if not entry.at(actual):
                break
            spent, elapsed = debit.at(actual), paid.at(actual)
            values[current.budget] -= spent
            values[current.unit] += values[current.scratch]
            values[current.scratch] = 0
            values[current.call.timer] += spent-elapsed
            if current.call.counter is not None:
                values[current.call.counter] += elapsed
        count = clock.at(actual)
        if leaf is not None and count:
            leaf.run(word, values, count, None, False)
    return actual, first is not None, False


@dataclass(frozen=True, slots=True)
class _SharedClock:
    payload: _Block
    clocks: tuple
    consumed: int
    changing_guards: tuple


def _sample_clocks(payload, word, values, clocks, horizon, stop):
    # Sweep changes in the difference between successive samples. A cap
    # contributes one possibly partial stride before its final plateau.
    changes = {horizon+1: 0}

    def change(at, delta):
        if delta and at <= horizon:
            changes[at] = changes.get(at, 0)+delta

    for clock in clocks:
        first, base = clock.start, clock.at(clock.start)
        change(first, base)
        change(first+1, -base)
        stride = clock.quantum
        if stride and base < clock.cap:
            full, tail = divmod(clock.cap-base-1, stride)
            last = first+1+full
            change(first+1, stride)
            change(last, tail+1-stride)
            change(last+1, -tail-1)

    start, ticks, stride = 1, 0, 0
    for at in sorted(changes):
        cap = ticks+(at-start)*stride
        if at > start and cap:
            first = payload.sampled(word, values, _Clock(stride, cap, start, ticks+stride), at-1, stop)
            if first is not None:
                return first
        start, ticks, stride = at, cap, stride+changes[at]
    return None


def _shared_clock_run(proof, word, values, steps, stop, dates):
    if any(not values[v] for v in proof.changing_guards):
        return None
    root = _Clock(1, None)
    schedule = []
    first = None
    for control in proof.clocks:
        if isinstance(control, _Recharge):
            debit, available, paid = _recharge_clocks(control, values, root)
            if stop == control.budget:
                first = debit.first(values[control.budget])
            elif stop == control.scratch:
                first = 1
            elif stop == control.call.timer:
                at = paid.first(1)
                if at is not None and paid.at(at) == available.at(at):
                    first = at
        else:
            debit = None
            timer = values[control.timer]
            quantum = timer+values[control.counter]
            paid = (_Clock(quantum, timer+(steps-1)*quantum, 1, timer)
                    if control.guard is None or values[control.guard] else _Clock(0, 0))
            if stop == control.counter:
                first = 1
        schedule.append((control, debit, paid))
    if stop is not None and proof.consumed >> stop & 1:
        if len(schedule) == 1:
            first = proof.payload.sampled(word, values, schedule[0][2], steps, stop)
        else:
            first = _sample_clocks(proof.payload, word, values, (paid for _, _, paid in schedule), steps, stop)
        if first is NotImplemented:
            return None
    if first is not None and first > steps:
        first = None
    actual = steps if first is None else first
    if not dates:
        ticks = sum(paid.at(actual) for _, _, paid in schedule)
        if ticks:
            proof.payload.run(word, values, ticks, None, False)
        for control, debit, paid in schedule:
            if debit is None:
                values[control.timer] += values[control.counter]
                values[control.counter] = 0
            else:
                spent, elapsed = debit.at(actual), paid.at(actual)
                values[control.budget] -= spent
                values[control.unit] += values[control.scratch]
                values[control.scratch] = 0
                values[control.call.timer] += spent-elapsed
                if control.call.counter is not None:
                    values[control.call.counter] += elapsed
    return actual, first is not None, False


def _recharge(atoms):
    if len(atoms) != 3:
        return None
    first, call, last = (atom[0] for atom in atoms)
    if not isinstance(call, _Call) or isinstance(first, _Call) or isinstance(last, _Call):
        return None
    sources, guards, targets = first
    restore, condition, destination = last
    if len(sources) != 2 or guards or len(targets) != 2 or len(restore) != 1 or condition or len(destination) != 1:
        return None
    unit, scratch = destination[0], restore[0]
    if unit not in sources or scratch == call.timer or set(targets) != {call.timer, scratch}:
        return None
    budget = sources[1] if sources[0] == unit else sources[0]
    plumbing = _mask((budget, unit, call.timer, scratch))
    if plumbing & atoms[1][4] or call.counter is not None and plumbing >> call.counter & 1:
        return None
    return _Recharge(budget, unit, scratch, call)


def _shared_clock(atoms):
    controls = consumed = produces = external_guards = 0
    clocks, payload = [], None
    at = 0
    while at < len(atoms):
        first = atoms[at][0]
        if isinstance(first, _Call):
            call = first
            if (call.counter is None or at+1 == len(atoms) or
                    atoms[at+1][0] != ((call.counter,), (), (call.timer,))):
                return None
            control, owned, internal = call, (call.timer, call.counter), 0
            at += 2
        else:
            control = _recharge(atoms[at:at+3])
            if control is None:
                return None
            call = control.call
            plumbing = control.budget, control.unit, control.scratch
            owned = (*plumbing, call.timer) if call.counter is None else (*plumbing, call.timer, call.counter)
            internal = _mask(plumbing)
            at += 3
        if call.flat is None or payload is not None and call.flat.rows != payload.rows:
            return None
        if payload is None:
            payload = call.flat
        mask = _mask(owned)
        if mask & controls:
            return None
        controls |= mask
        if call.guard is not None and not internal >> call.guard & 1:
            external_guards |= 1 << call.guard
        clocks.append(control)
    if payload is None or len(clocks) == 1 and isinstance(clocks[0], _Recharge):
        return None
    reads = 0
    for sources, guards, targets in payload.rows:
        consumed |= _mask(sources)
        reads |= _mask(guards)
        produces |= _mask(targets)
    if controls & (consumed | reads | produces | external_guards) or consumed & external_guards:
        return None
    return _SharedClock(payload, tuple(clocks), consumed, tuple(_bits(external_guards & produces)))


def _rearmed(atoms):
    controls, guards, rows = [], set(), []
    at = 0
    while at < len(atoms):
        operation = atoms[at][0]
        if isinstance(operation, _Call):
            if (operation.counter is None or operation.flat is None or
                    at+1 == len(atoms) or atoms[at+1][0] != ((operation.counter,), (), (operation.timer,))):
                return None
            controls.extend((operation.timer, operation.counter))
            if operation.guard is not None:
                guards.add(operation.guard)
            rows.extend(operation.flat.rows)
            at += 2
        else:
            rows.append(operation)
            at += 1
    if not controls or len(set(controls)) != len(controls):
        return None
    fixed = set(controls)
    if any(v in fixed for row in rows for role in row for v in role):
        return None
    if fixed & guards or any(v in guards for row in rows for v in row[0]):
        return None
    return tuple(controls), tuple(sorted(guards)), _Block(tuple(rows))


@dataclass(frozen=True, slots=True)
class _OrderedClock:
    indices: tuple
    operations: tuple
    changing_guards: tuple


def _ordered_clock(atoms, rearmed):
    _, guards, body = rearmed
    touched, targets = 0, 0
    for sources, conditions, output in body.rows:
        if len(sources) != 1 or conditions or len(output) > 1:
            return None
        targets |= _mask(output)
        touched |= 1 << sources[0] | _mask(output)
        if touched.bit_count() > 16:
            return None
    indices = tuple(_bits(touched))
    local = {v: i for i, v in enumerate(indices)}
    sink = len(indices)

    def transfer_map(rows):
        mapping = list(range(sink+1))
        for sources, _, output in reversed(rows):
            mapping[local[sources[0]]] = mapping[local[output[0]]] if output else sink
        return tuple(mapping)

    operations, rows = [], []
    at = 0
    while at < len(atoms):
        row = atoms[at][0]
        if isinstance(row, _Call):
            if rows:
                operations.append((transfer_map(rows), None))
                rows.clear()
            operations.append((transfer_map(row.flat.rows), row))
            at += 2
        else:
            rows.append(row)
            at += 1
    if rows:
        operations.append((transfer_map(rows), None))
    return _OrderedClock(indices, tuple(operations), tuple(v for v in guards if targets >> v & 1))


def _transfer_power(mapping, exponent):
    if exponent == 1:
        return mapping
    if not exponent:
        return tuple(range(len(mapping)))
    if exponent <= len(mapping):
        result = tuple(range(len(mapping)))
        while exponent:
            if exponent & 1:
                result = tuple(mapping[v] for v in result)
            exponent >>= 1
            if exponent:
                mapping = tuple(mapping[v] for v in mapping)
        return result
    # Each entry follows a single index orbit, including the absorbing sink.
    result = []
    for v in range(len(mapping)):
        path, seen = [], {}
        while v not in seen:
            seen[v] = len(path)
            path.append(v)
            v = mapping[v]
        start = seen[v]
        result.append(path[start+(exponent-start) % (len(path)-start)])
    return tuple(result)


def _ordered_clock_run(proof, values, steps, stop, dates):
    if any(not values[v] for v in proof.changing_guards):
        return None
    indices = proof.indices
    sink = len(indices)
    first = steady = tuple(range(sink+1))
    controls = []
    date = None
    for mapping, call in proof.operations:
        if call is None:
            enter = repeat = mapping
        else:
            timer, counter = values[call.timer], values[call.counter]
            controls.append((call.timer, call.counter, timer+counter))
            if stop == call.counter:
                date = 1
            if call.guard is not None and not values[call.guard]:
                continue
            enter = _transfer_power(mapping, timer)
            repeat = enter if not counter else _transfer_power(mapping, timer+counter)
        first = tuple(enter[v] for v in first)
        steady = tuple(repeat[v] for v in steady)

    if stop in indices:
        observed = indices.index(stop)
        mask = 0
        for i, v in enumerate(indices):
            if values[v]:
                mask |= 1 << first[i]
        # A cycle containing STOP has at most `sink` positions. If each of
        # its first-period samples is occupied, each contributor returns
        # forever. Off-cycle STOP must be empty by sample `sink+1`.
        for at in range(1, min(steps, sink+1)+1):
            if not mask >> observed & 1:
                date = at
                break
            next_mask = 0
            for i in _bits(mask):
                next_mask |= 1 << steady[i]
            mask = next_mask
    actual = steps if date is None else date
    if not dates:
        tail = _transfer_power(steady, actual-1)
        output = [0]*(sink+1)
        for i, v in enumerate(indices):
            target = tail[first[i]]
            if target != sink:
                output[target] += values[v]
        for v, value in zip(indices, output):
            values[v] = value
        for timer, counter, credit in controls:
            values[timer], values[counter] = credit, 0
    return actual, date is not None, False


@dataclass(frozen=True, slots=True)
class _Group:
    operations: tuple
    reads: int
    writes: int
    activation: tuple = ()
    external: tuple = ()
    call_mask: int = 0
    targets: int = 0
    idle: _Idle | None = None
    rearmed: tuple | None = None
    recharge: _Recharge | None = None
    consumed: int = 0
    shared_clock: _SharedClock | None = None
    ordered_clock: _OrderedClock | None = None


@dataclass(frozen=True, slots=True)
class _Level:
    groups: tuple
    additive: int = 0


def _group(atoms, single):
    operations, ordinary = [], []
    reads = writes = targets = consumed = 0
    calls = []
    for operation, sources, guards, produces, _ in atoms:
        reads |= sources | guards
        writes |= sources | produces
        consumed |= sources
        if isinstance(operation, _Call):
            if ordinary:
                operations.append(_Block(tuple(ordinary)))
                ordinary.clear()
            calls.append((len(operations), operation, produces))
            operations.append(operation)
        else:
            ordinary.append(operation)
            targets |= produces
    if ordinary:
        operations.append(_Block(tuple(ordinary)))
    # A one-operation group can use the idempotent call/flat path. Its
    # recursive footprint is only needed during compilation and STOP routing.
    if len(operations) == 1:
        return _Group(tuple(operations), 0, writes if not single else 0)
    external = [0]*len(operations)
    produced = targets
    for index, _, output in calls:
        external[index] = produced
        produced |= output
    produced = 0
    for index, _, output in reversed(calls):
        external[index] |= produced
        produced |= output
    blocks = tuple(op.rows for op in operations if isinstance(op, _Block))
    ordinary_rows = blocks[0] if len(blocks) == 1 else tuple(row for rows in blocks for row in rows)
    idle = _Idle(ordinary_rows) if ordinary_rows else None
    rearmed, recharge = _rearmed(atoms), _recharge(atoms)
    shared = _shared_clock(atoms) if recharge is None else None
    ordered = _ordered_clock(atoms, rearmed) if rearmed is not None and shared is None else None
    return _Group(tuple(operations), reads, writes, tuple(calls), tuple(external),
                  sum(1 << index for index, _, _ in calls), targets, idle,
                  rearmed, recharge, consumed, shared, ordered)


def _level(atoms):
    sources = guards = produces = 0
    for _, source, guard, target, _ in atoms:
        sources |= source
        guards |= guard
        produces |= target
    reads, writes = sources | guards, sources | produces
    if len(atoms) == 1 or all(not isinstance(atom[0], _Call) for atom in atoms):
        return _Level((_group(atoms, True),)), sources, guards, produces
    mutable = reads & writes
    parent = list(range(len(atoms)))

    def find(i):
        while i != parent[i]:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def join(i, j):
        left, right = find(i), find(j)
        if left != right:
            parent[right] = left

    if len(atoms) <= 8:
        for i, (_, source, guard, target, _) in enumerate(atoms):
            read, write = source | guard, (source | target) & mutable
            for j in range(i):
                _, earlier_source, earlier_guard, earlier_target, _ = atoms[j]
                earlier_read = earlier_source | earlier_guard
                earlier_write = (earlier_source | earlier_target) & mutable
                if (read | write) & earlier_write or write & earlier_read:
                    join(i, j)
    else:
        owners = {}
        for i, (_, source, guard, target, _) in enumerate(atoms):
            for v in _bits((source | guard | target) & mutable):
                join(i, owners.setdefault(v, i))
    buckets = {}
    for i, atom in enumerate(atoms):
        buckets.setdefault(find(i), []).append(atom)
    single = len(buckets) == 1
    groups = tuple(_group(bucket, single) for bucket in buckets.values())
    return _Level(groups, 0 if single else writes & ~reads), sources, guards, produces


def _residual_level(word, group, inactive):
    if word.width > 128 or len(group.operations) > 256:
        return None
    pool = word.pool
    journal = pool._journal
    if journal is not None:
        from d0_journal import runtime_bytes

    cache = getattr(pool, '_hierarchy_residual_levels', None)
    if cache is None:
        cache = pool._hierarchy_residual_levels = {}, set()
        if journal is not None:
            journal.retained += runtime_bytes(cache)
    levels, rejected = cache
    key = word, id(group), inactive
    if key in levels:
        return levels[key]
    if key in rejected or len(levels) >= 32:
        return None

    events = word.program
    atoms, budget = [], 256
    for index, op in enumerate(group.operations):
        if isinstance(op, _Block):
            budget -= len(op.rows)
            if budget < 0:
                break
            for row in op.rows:
                s, g, t = row
                atoms.append((row, _mask(s), _mask(g), _mask(t), 0))
        elif not inactive >> index & 1:
            budget -= op.end-op.start
            if budget < 0:
                break
            sources = guards = produces = 0
            for pc in range(op.start+1, op.end-1):
                _, row = events[pc]
                if row is not None:
                    s, g, t = row
                    sources |= _mask(s)
                    guards |= _mask(g)
                    produces |= _mask(t)
            # Keep the original call's flat preparation, scope and ordinal.
            atoms.append((op, sources | (1 << op.timer),
                          guards | (0 if op.guard is None else 1 << op.guard),
                          produces | (0 if op.counter is None else 1 << op.counter),
                          sources | guards | produces))
    else:
        if len(atoms) > 1:
            level = _level(atoms)[0]
            if len(level.groups) > 1:
                # Group accelerators use id(group). Keep admitted variants alive
                # for as long as those RAM-only caches can refer to them.
                before = levels.__sizeof__()
                levels[key] = level
                if journal is not None:
                    shared = tuple(atom[0] for atom in atoms)
                    journal.retained += (levels.__sizeof__()-before+runtime_bytes(key, (word,))
                                         + runtime_bytes(level, shared))
                return level

    if len(rejected) < 128:
        before = rejected.__sizeof__()
        rejected.add(key)
        if journal is not None:
            journal.retained += rejected.__sizeof__()-before+runtime_bytes(key, (word,))
    return None


def _tape(events):
    levels = [None]
    stack = [[0, None, [], 0, 0]]
    for pc, (tag, row) in enumerate(events):
        if tag == 0:
            sources, guards, targets = row
            stack[-1][2].append((row, _mask(sources), _mask(guards), _mask(targets), 0))
        elif tag == 1:
            stack.append([len(levels), row, [], pc, 0])
            levels.append(None)
        else:
            index, header, atoms, start, _ = stack.pop()
            levels[index], sources, guards, produces = _level(atoms)
            groups = levels[index].groups
            flat = None
            if len(groups) == 1:
                operations = groups[0].operations
                if len(operations) == 1 and isinstance(operations[0], _Block):
                    flat = operations[0]
            ordinal = stack[-1][4]
            stack[-1][4] += 1
            direct = len(stack) == 1
            if direct and flat is not None:
                flat.direct = ordinal
            timer, condition, counter = header
            guard = condition[0] if condition else None
            stopping = guard if guard is not None and sources >> guard & 1 else None
            call = _Call(timer[0], guard, counter[0] if counter else None, index, stopping, flat, start,
                         pc+1, ordinal, direct)
            stack[-1][2].append((call, sources | _mask(timer), guards | _mask(condition),
                                 produces | _mask(counter), sources | guards | produces))
    levels[0] = _level(stack[0][2])[0]
    return tuple(levels)


class _LevelRun:
    __slots__ = ('groups', 'stop', 'steps', 'owner', 'order', 'position', 'found', 'never', 'dates', 'scope')

    def __init__(self, level, steps, stop, dates=False, scope=None):
        groups = level.groups
        self.groups, self.stop, self.steps = groups, stop, steps
        self.dates = dates
        self.scope = scope
        self.owner = -1
        if stop is not None and not (level.additive >> stop & 1):
            if len(groups) == 1:
                self.owner = 0
            else:
                self.owner = next((i for i, group in enumerate(groups) if group.writes >> stop & 1), -1)
        if dates:
            self.order = (self.owner,) if self.owner >= 0 else ()
        else:
            self.order = (tuple(range(len(groups))) if self.owner <= 0 else
                          (self.owner, *range(self.owner), *range(self.owner+1, len(groups))))
        self.position, self.found, self.never = 0, False, stop is not None and self.owner < 0

    def advance(self, tape, word, values, previous):
        if previous is not None and self.order[self.position-1] == self.owner:
            self.steps, self.found, self.never = previous
        while self.position < len(self.order):
            index = self.order[self.position]
            self.position += 1
            group = self.groups[index]
            stop = self.stop if index == self.owner else None
            if group.call_mask and self.steps >= 64 and getattr(word.pool, '_hierarchy_payment_plans', None):
                result = run_ordered_payments(word, group, values, self.steps, stop,
                                              self.dates, self.scope, hot_only=True)
                if result is not None:
                    if index == self.owner:
                        self.steps, self.found, self.never = result
                    continue
            return _GroupRun(group, values, self.steps, stop, self.dates, self.scope)
        return self.steps, self.found, self.never



def _feedback_boundary(group):
    if len(group.activation) != 1:
        return None
    pc, call, _ = group.activation[0]
    if pc != 1 or call.guard is not None or call.flat is None:
        return None
    prefix = group.operations[0].rows
    if len(prefix) > 3:
        return None
    for sources, guards, targets in prefix:
        if len(sources) == 2 and call.timer in targets:
            return sources, guards
    return None


def _feedback_branch(control, values):
    (left, right), guards = control
    a, b = values[left], values[right]
    if not a or not b or guards and (not values[guards[0]] or len(guards) == 2 and not values[guards[1]]):
        return 0
    return 1 if a < b else 2 if a == b else 3


class _GroupRun:
    __slots__ = ('group', 'steps', 'stop', 'at', 'pc', 'call', 'acted', 'reads',
                 'flags', 'observers', 'checkpoint', 'baseline', 'power', 'period', 'never', 'dates', 'inactive',
                 'wait', 'lower_after_probe', 'scope', 'feedback_retry', 'repartitioned')

    def __init__(self, group, values, steps, stop, dates, scope=None):
        self.group, self.steps, self.stop = group, steps, stop
        self.dates = dates
        self.scope = scope
        self.at = self.pc = 0
        self.inactive = 0
        self.repartitioned = False
        self.call = None
        self.acted = self.never = False
        self.wait = _WAIT_PENDING if group.idle is not None and steps >= _WAIT_MIN else 0
        self.lower_after_probe = 0
        self.feedback_retry = None
        self.reads = ()
        if steps > 2 and group.reads and (group.reads | group.writes).bit_count() <= 128:
            self.reads = tuple(_bits(group.consumed))
            self.flags = tuple(_bits(group.reads & ~group.consumed))
            self.observers = tuple(_bits(group.writes & ~group.consumed))
            self.checkpoint = self._key(values)
            self.baseline = tuple(map(values.__getitem__, self.observers))
            self.power, self.period = 1, 0

    def _key(self, values):
        # An unconsumed guard is nondecreasing and only its positivity is read.
        core = tuple(map(values.__getitem__, self.reads))
        return core if not self.flags else core + tuple(bool(values[v]) for v in self.flags)

    def _cheap_probe(self):
        for _, call, _ in self.group.activation:
            if call.flat is None or len(call.flat.rows) > 2:
                return False
            if len(call.flat.rows) == 2:
                (left, _, a), (right, _, b) = call.flat.rows
                if any(v in a for v in right) and any(v in b for v in left):
                    return False
        return True

    def _short_first_call(self, values):
        if len(self.group.activation) != 1:
            return False
        at, call, _ = self.group.activation[0]
        return (not at and call.flat is not None and len(call.flat.rows) <= 8 and
                values[call.timer] <= 4)

    def _inactive(self, values):
        reachable, active, blocked = self.group.targets, 0, []
        for index, call, produces in self.group.activation:
            mask = (0 if values[call.timer] else 1 << call.timer)
            if call.guard is not None and not values[call.guard]:
                mask |= 1 << call.guard
            if mask:
                blocked.append((1 << index, mask, produces))
            else:
                active |= 1 << index
                reachable |= produces
        while blocked:
            waiting = []
            for bit, mask, produces in blocked:
                if mask & ~reachable:
                    waiting.append((bit, mask, produces))
                else:
                    active |= bit
                    reachable |= produces
            if len(waiting) == len(blocked):
                break
            blocked = waiting
        return self.group.call_mask ^ active

    def _idle(self, word, values):
        remaining = self.steps-self.at
        if self.group.idle is None:
            return self.steps, False, self.stop is not None
        elapsed, found, never = self.group.idle.run(word, values, remaining, self.stop, self.dates)
        return self.at+elapsed, found, never

    def _wait(self, word, values):
        self.wait = 0
        idle = self.group.idle
        remaining = self.steps-self.at
        if remaining < _WAIT_MIN or len(idle.rows)+len(self.group.activation) > 256:
            return None
        if any(values[call.timer] and (call.guard is None or values[call.guard])
               for _, call, _ in self.group.activation):
            return None
        prefix, never_active = idle.before_activation(word, self.group.operations, values, remaining)
        if prefix < 8:
            return None
        elapsed, found, never_zero = idle.run(word, values, prefix, self.stop, self.dates and prefix == remaining)
        self.at += elapsed
        if found or self.at == self.steps:
            return self.at, found, never_active and never_zero
        if self.reads:
            self.period += elapsed
        return None

    def _returned(self, call, elapsed, values):
        values[call.timer] -= elapsed
        if call.counter is not None:
            values[call.counter] += elapsed
        self.acted |= bool(elapsed)
        if self.group.call_mask:
            if self.group.idle is not None and self.steps-self.at >= _WAIT_MIN:
                self.wait = _WAIT_CALLED
            index = self.pc-1
            external = self.group.external[index]
            if (not values[call.timer] and not external >> call.timer & 1 or
                    call.guard is not None and not values[call.guard] and not external >> call.guard & 1):
                self.inactive |= 1 << index

    def _feedback(self, tape, word, values, horizon):
        if horizon < 64:
            return None

        def exact_pass(state):
            _drive(tape, word, state, _GroupRun(self.group, state, 1, None, False, self.scope))

        result = run_feedback_group(word, self.group, values, horizon, self.stop, self.dates,
                                    exact_pass, self.scope)
        if isinstance(result, FeedbackPrefix):
            self.at += result.steps
            self.pc = 0
            self.acted = False
            self.inactive = self._inactive(values)
            self.wait = _WAIT_PENDING if self.group.idle is not None and self.steps-self.at >= _WAIT_MIN else 0
            self.lower_after_probe = 0
            if self.reads:
                self.checkpoint = self._key(values)
                self.baseline = tuple(map(values.__getitem__, self.observers))
                self.power, self.period = 1, 0
            return None
        return result

    def _lower(self, word, values, horizon):
        result = run_autonomous_group(word, self.group, values, horizon, self.stop, self.dates)
        if result is not None:
            return result
        large = horizon >= 1 << 16
        payments = not word.deltas and horizon >= 64 and (large or self.dates or self.stop is None)
        if payments and large:
            # A conservative lowering can still run another hierarchical
            # evaluator. Try the bounded calendar before that work at large T.
            result = run_ordered_payments(word, self.group, values, horizon, self.stop, self.dates, self.scope)
            if result is not None:
                return result
        result = run_bounded_group(word, self.group, values, horizon, self.stop, self.dates)
        if result is None and payments and not large:
            result = run_ordered_payments(word, self.group, values, horizon, self.stop, self.dates, self.scope)
        return result

    def _repartition(self, word):
        if not self.inactive or self.inactive == self.group.call_mask or self.at == self.steps:
            return None
        level = _residual_level(word, self.group, self.inactive)
        if level is None:
            return None
        self.repartitioned = True
        return _LevelRun(level, self.steps-self.at, self.stop, self.dates, self.scope)

    def advance(self, tape, word, values, previous):
        if self.repartitioned:
            elapsed, found, never = previous
            return self.at+elapsed, found, never or self.never
        operations = self.group.operations
        if len(operations) == 1 and isinstance(operations[0], _Block):
            return operations[0].run(word, values, self.steps, self.stop, self.dates)
        isolated_timer = self.dates and len(operations) == 1 and self.stop == operations[0].timer
        if not self.pc and not self.at and self.group.call_mask and (self.steps > 1 or self.dates):
            rearmed = self.group.rearmed
            if rearmed is not None:
                controls, guards, body = rearmed
                if all(values[v] == 1-(i & 1) for i, v in enumerate(controls)) and all(values[v] for v in guards):
                    return body.run(word, values, self.steps, self.stop, self.dates)
            if self.group.recharge is not None:
                result = _recharge_run(self.group.recharge, tape, word, values, self.steps, self.stop, self.dates)
                if result is not None:
                    return result
            if self.group.shared_clock is not None:
                result = _shared_clock_run(self.group.shared_clock, word, values, self.steps, self.stop, self.dates)
                if result is not None:
                    return result
            if self.group.ordered_clock is not None and self.steps >= 8:
                result = _ordered_clock_run(self.group.ordered_clock, values, self.steps, self.stop, self.dates)
                if result is not None:
                    return result
            self.inactive = self._inactive(values)
            if self.inactive == self.group.call_mask:
                return self._idle(word, values)
            if self.stop is not None and self.steps >= 10:
                if self._cheap_probe():
                    self.lower_after_probe = 2
                elif self.steps >= 17 and self._short_first_call(values):
                    self.lower_after_probe = 1
            if not self.lower_after_probe:
                lowered = self._lower(word, values, self.steps)
                if lowered is not None:
                    return lowered
                if self.steps >= 66:
                    control = _feedback_boundary(self.group)
                    if control is not None:
                        self.feedback_retry = control, _feedback_branch(control, values), False
                feedback = self._feedback(tape, word, values, self.steps)
                if self.at:
                    self.feedback_retry = None
                if feedback is not None:
                    return feedback
                if self.at and (residual := self._repartition(word)) is not None:
                    return residual
        if previous is not None:
            elapsed = previous[0]
            call = self.call
            if isolated_timer:
                return (1, True, False) if elapsed == values[call.timer] else (self.steps, False, True)
            self._returned(call, elapsed, values)
            self.call = None
        while self.at < self.steps:
            if self.wait == _WAIT_READY and not self.pc:
                outcome = self._wait(word, values)
                if outcome is not None:
                    return outcome
            while self.pc < len(operations):
                index = self.pc
                operation = operations[index]
                self.pc = index+1
                if isinstance(operation, _Block):
                    rows = operation.rows
                    self.acted |= operation.once(word, values) if len(rows) >= 64 else one_pass(rows, values)
                elif (not self.inactive >> index & 1 and values[operation.timer] and
                      (operation.guard is None or values[operation.guard])):
                    if isolated_timer and operation.stopping is None:
                        return 1, True, False
                    child = operation.flat
                    if (self.scope is not None and child is not None and child.prepared is None and
                            len(child.rows) > 1 and values[operation.timer] > 1):
                        parent, embedding = self.scope
                        child.prepare(word, (parent, operation.ordinal, embedding))
                    if (self.dates and len(operations) == 1 and not isolated_timer and child is not None and
                            values[operation.timer] > 1):
                        zero = child.endpoint(word, values, values[operation.timer], operation.stopping, self.stop)
                        if zero is not None:
                            return (1, True, False) if zero else (self.steps, False, True)
                        if word.calls == 1 and word.call_spans == ((0, len(word.program)),):
                            result = _projected_date(word, values, self.steps, self.stop)
                            if result is not None:
                                return result.steps, result.terminated, result.status == 'NEVER'
                    if child is not None:
                        elapsed, _, _ = child.run(word, values, values[operation.timer],
                                                  operation.stopping, isolated_timer)
                        if isolated_timer:
                            return ((1, True, False) if elapsed == values[operation.timer] else
                                    (self.steps, False, True))
                        self._returned(operation, elapsed, values)
                        continue
                    self.call = operation
                    scope = operation.child_scope(word, self.scope)
                    return _LevelRun(tape[operation.body], values[operation.timer], operation.stopping, isolated_timer,
                                     scope)
            self.at += 1
            if self.stop is not None and not values[self.stop]:
                return self.at, True, False
            if not self.acted or len(operations) == 1:
                # An isolated call exhausts its timer or leaves its guard at
                # zero. Neither can recover without another operation.
                return self.steps, False, self.stop is not None
            if self.at < self.steps and self.group.call_mask and self.inactive == self.group.call_mask:
                return self._idle(word, values)
            # Observe four call-free passes before asking the flat probe.
            # A completed CALL makes a later call-free interval eligible.
            if self.wait == _WAIT_CALLED:
                self.wait = _WAIT_PENDING
            elif 0 < self.wait < _WAIT_READY:
                self.wait += 1
            if self.reads and self.at < self.steps:
                self.period += 1
                key = self._key(values)
                if key == self.checkpoint:
                    repeats = (self.steps-self.at)//self.period
                    if repeats:
                        for v, initial in zip(self.observers, self.baseline):
                            values[v] += repeats*(values[v]-initial)
                        self.at += repeats*self.period
                    self.never = self.stop is not None
                    self.reads = ()
                elif self.period >= self.power:
                    self.checkpoint = key
                    self.baseline = tuple(map(values.__getitem__, self.observers))
                    self.power = 2*self.period
                    self.period = 0
            if self.feedback_retry is not None and self.steps-self.at >= 64:
                control, branch, changed = self.feedback_retry
                current = _feedback_branch(control, values)
                if current != branch:
                    self.feedback_retry = control, current, True
                elif changed:
                    self.feedback_retry = None
                    self.pc, self.acted = 0, False
                    feedback = self._feedback(tape, word, values, self.steps-self.at)
                    if feedback is not None:
                        elapsed, found, never = feedback
                        return self.at+elapsed, found, never
            probe_ready = self.at == self.lower_after_probe
            if probe_ready:
                remaining = self.steps-self.at
                lowered = self._lower(word, values, remaining)
                if lowered is None:
                    lowered = self._feedback(tape, word, values, remaining)
                if lowered is not None:
                    elapsed, found, never = lowered
                    return self.at+elapsed, found, never
            if self.at == 1 and self.steps-self.at >= 16:
                jumped = run_rearmed_cut_group(word, self.group, values, self.steps-self.at, self.stop, self.dates)
                if jumped is not None:
                    elapsed, found, spent = jumped
                    self.at += elapsed
                    if found or self.at == self.steps:
                        return self.at, found, self.never and not found
                    if spent:
                        return self._idle(word, values)
                    # One partial call may remain. Its ordinary execution
                    # checks the next root boundary and then enters idle.
                    self.wait, self.reads, self.feedback_retry = 0, (), None
            # Let the original first pass learn its child links before
            # we run the reduced groups for the remaining horizon.
            if self.inactive and (probe_ready or self.at == 1 and not self.lower_after_probe):
                if (residual := self._repartition(word)) is not None:
                    return residual
            self.pc, self.acted = 0, False
        return self.at, False, self.never


def _date_slice(events, width, stop):
    # Close the dependencies across all pass boundaries. A retained effect
    # also retains the timer and guard of every enclosing call.
    parents, stack = [-1]*len(events), []
    writers = [[] for _ in range(width)]
    for pc, (tag, row) in enumerate(events):
        if tag == 2:
            stack.pop()
            continue
        if stack:
            parents[pc] = stack[-1]
        if tag == 1:
            stack.append(pc)
        for v in row[0]+row[2]:
            writers[v].append(pc)
    live, pending = 1 << stop, [stop]
    keep = bytearray(len(events))
    while pending:
        for pc in writers[pending.pop()]:
            while pc >= 0 and not keep[pc]:
                keep[pc] = 1
                sources, guards, _ = events[pc][1]
                for v in sources+guards:
                    if not live >> v & 1:
                        live |= 1 << v
                        pending.append(v)
                pc = parents[pc]
    if live.bit_count() >= width:
        return None
    projected = []
    for pc, (tag, row) in enumerate(events):
        if tag == 2:
            start = stack.pop()
            if start is not None:
                if len(projected) == start+1:
                    # Nothing in the body can change a live variable, so a
                    # positive guard stays positive and the full timer moves.
                    projected[start] = 0, projected[start][1]
                else:
                    projected.append((2, None))
            continue
        if tag == 1:
            stack.append(len(projected) if keep[pc] else None)
        if keep[pc]:
            sources, guards, targets = row
            projected.append((tag, (sources, guards, tuple(v for v in targets if live >> v & 1))))
    return projected


_NO_DATE_DAG_ENTRY = object()
_DATE_SPILL_BYTES = 1 << 20


def _date_dag_bound(word):
    if word.width > 128 or len(word.program) > 256:
        return None
    pool = word.pool
    bounds = getattr(pool, '_hierarchy_stop_dag', None)
    if bounds is None:
        bounds = pool._hierarchy_stop_dag = {}
    proof = bounds.get(word, _NO_DATE_DAG_ENTRY)
    if proof is _NO_DATE_DAG_ENTRY:
        if len(bounds) >= 256:
            return None
        from hierarchy_stop_dag import activation_bound

        passes = activation_bound(word.program)
        simple = all(end-start == 3 for start, end in word.call_spans)
        proof = None if passes is None else (passes << 1) | simple
        bounds[word] = proof
        if (journal := pool._journal) is not None:
            journal.retained += 64
    return proof


class _DateSpill:
    """Retain overflow projections in private pools with independent ownership."""

    __slots__ = ('entries', 'bytes')

    def __init__(self):
        self.entries = OrderedDict()
        self.bytes = 0

    def discard(self, key):
        plan, charged, _ = self.entries.pop(key)
        self.bytes -= charged
        vars(plan[0].pool).clear()

    def remember(self, key, plan, charged, stamp, previous):
        if charged > _DATE_SPILL_BYTES:
            if previous is not None:
                self.discard(key)
            else:
                vars(plan[0].pool).clear()
            return
        self.entries[key] = plan, charged, stamp
        self.bytes += charged-(0 if previous is None else previous[1])
        self.entries.move_to_end(key)
        while self.bytes > _DATE_SPILL_BYTES:
            self.discard(next(iter(self.entries)))


def _date_in_slice(pool, spill, key, plan, previous, values, steps):
    analysis, mapping, variable = plan
    before = spill.bytes
    try:
        date = analysis.first_zero_until(tuple(map(values.__getitem__, mapping)), steps, variable)
        stamp = analysis.pool._journal.retained
        if previous is not None and previous[2] == stamp:
            spill.entries.move_to_end(key)
        else:
            from d0_journal import restored_bytes

            # Recount only on admission or growth. The mutation journal's
            # estimate omits some of the private pools' Python containers.
            charged = 192+mapping.__sizeof__()+restored_bytes(analysis.pool)
            spill.remember(key, plan, charged, stamp, previous)
        return date
    except BaseException:
        if key in spill.entries:
            spill.discard(key)
        else:
            vars(analysis.pool).clear()
        raise
    finally:
        if (journal := pool._journal) is not None:
            journal.retained += spill.bytes-before


def _projected_date(word, values, steps, stop):
    if word.width < 4 or len(word.program) > 256 or steps < 64 and max(values) < 4096:
        return None
    pool = word.pool
    cache = getattr(pool, '_hierarchy_date_slices', None)
    if cache is None:
        cache = pool._hierarchy_date_slices = {}, set()
    plans, rejected = cache
    key = word, stop
    plan = plans.get(key)
    spill = getattr(pool, '_hierarchy_date_spill', None)
    entry = None if plan is not None or spill is None else spill.entries.get(key)
    transient = entry is not None
    previous = None
    if entry is not None:
        plan, previous = entry[0], entry
    elif plan is None and key not in rejected:
        events = _date_slice(word.program, word.width, stop)
        if events:
            from components import Analysis, _normalize, _split

            local, mapping = _normalize(events)
            variable = mapping.index(stop)
            if len(plans) < 64:
                plan = plans[key] = Analysis(pool, _split(pool, local, len(mapping))), mapping, variable
                if (journal := pool._journal) is not None:
                    journal.retained += 152+mapping.__sizeof__()
            else:
                from d0 import Pool
                from d0_journal import Journal

                scratch = Pool()
                if spill is None:
                    spill = pool._hierarchy_date_spill = _DateSpill()
                    if (journal := pool._journal) is not None:
                        journal.retained += spill.__sizeof__()+spill.entries.__sizeof__()
                scratch._journal = Journal(False)
                try:
                    plan = Analysis(scratch, _split(scratch, local, len(mapping))), mapping, variable
                except BaseException:
                    vars(scratch).clear()
                    raise
                transient = True
        elif len(rejected) < 128:
            rejected.add(key)
            if (journal := pool._journal) is not None:
                journal.retained += 88
    if plan is None:
        return None
    if transient:
        date = _date_in_slice(pool, spill, key, plan, previous, values, steps)
    else:
        analysis, mapping, variable = plan
        date = analysis.first_zero_until(tuple(map(values.__getitem__, mapping)), steps, variable)
    found = date.status == 'FOUND'
    return Result(values, date.steps if found else steps, date.steps if found else None, date.status, {})


def _drive(tape, word, state, root):
    stack, previous = [root], None
    while stack:
        outcome = stack[-1].advance(tape, word, state, previous)
        if isinstance(outcome, tuple):
            stack.pop()
            previous = outcome
        else:
            stack.append(outcome)
            previous = None
    return previous


_MAX_DEPTH = 4
_MAX_EVENTS = 64
_MAX_WIDTH = 32
_MAX_STEPS = 8
_MAX_CALL_PASSES = 64
_ROW_BUDGET = 768


def _short_tape(events):
    """Share original row tuples and group consecutive rows into one pass."""
    body, rows, stack = [], [], []

    def flush():
        if rows:
            body.append((0, tuple(rows)))
            rows.clear()

    for tag, row in events:
        if tag == 0:
            rows.append(row)
        elif tag == 1:
            flush()
            stack.append((body, row))
            body = []
        else:
            flush()
            child = tuple(body)
            body, (sources, guards, targets) = stack.pop()
            leaf = child[0][1] if len(child) == 1 and child[0][0] == 0 and len(child[0][1]) == 1 else None
            body.append((1, sources[0], guards[0] if guards else -1, targets[0] if targets else -1,
                         child, leaf))
    flush()
    return tuple(body)


def _short_pass(tape, state, credits, persistent=False):
    for op in tape:
        if not op[0]:
            one_pass(op[1], state)
            continue
        _, timer, guard, counter, body, leaf = op
        amount = state[timer]
        if not amount or guard != -1 and not state[guard]:
            continue
        if leaf is not None:
            one_pass(leaf, state)
            count = 1 if guard != -1 and not state[guard] else amount
        elif persistent:
            # T=1 of a sole flat block uses only one_pass. Nested calls
            # and any other timer need the normal learned evaluation.
            if amount != 1 or len(body) != 1 or body[0][0]:
                return False
            one_pass(body[0][1], state)
            count = 1
        elif 2 <= amount <= 4 and len(body) == 1 and not body[0][0] and len(body[0][1]) <= 4:
            rows = body[0][1]
            for count in range(1, amount+1):
                credits[0] -= 1
                if credits[0] < 0:
                    return False
                one_pass(rows, state)
                if guard != -1 and not state[guard]:
                    break
        else:
            for count in range(1, amount+1):
                credits[0] -= 1
                if credits[0] < 0 or not _short_pass(body, state, credits):
                    return False
                if guard != -1 and not state[guard]:
                    break
        state[timer] -= count
        if counter != -1:
            state[counter] += count
    return True



def _run_short(word, events, values, steps, stop, single, persistent=False):
    cached = word._hierarchy_short
    code = _short_tape(events) if cached is None else cached[0]
    state = list(values)
    budget = [min(_MAX_CALL_PASSES, _ROW_BUDGET//len(events))]
    for elapsed in range(1, steps+1):
        if not _short_pass(code, state, budget, persistent):
            # The fallback starts from the original input and builds its
            # normal tape, so later requests skip the short attempt.
            return None
        if stop is not None and not state[stop]:
            status, horizon = 'FOUND', elapsed
            break
        if single:
            status, horizon = ('NEVER' if stop is not None else 'UP_TO'), steps
            break
    else:
        status, horizon = 'UP_TO', steps
    if cached is None:
        journal = word.pool._journal
        owner = None
        if journal is not None:
            from weakref import ref

            owner = ref(journal)
        word._hierarchy_short = cached = code, owner
        if journal is not None:
            from d0_journal import runtime_bytes

            journal.retained += runtime_bytes(cached, (word, word.pool, *(row for _, row in events)))
    return Result(tuple(state), horizon, horizon if status == 'FOUND' else None, status, {})


def _private_chain(syntax, values, steps, stop=None, *, dates=False):
    """Timer and counter coordinates are private by the _ChainWord certificate."""
    depth, counters, leaf = syntax
    flags = counters.to_bytes((depth+7)//8,'little')
    state = list(values)
    timer = 0
    for at in range(depth):
        amount = state[timer]
        if not amount:
            break
        counter = flags[at//8] >> (at%8) & 1
        state[timer] = 0
        if counter:
            state[timer+1] += amount
        timer += 1+counter
    else:
        sources, guards, targets = leaf
        first_guard = timer+sources
        if not guards or state[first_guard] and (guards == 1 or state[first_guard+1]):
            amount = state[timer]
            if sources == 2:
                amount = min(amount, state[timer+1])
                state[timer+1] -= amount
            if amount:
                state[timer] -= amount
                first_target = first_guard+guards
                if targets:
                    state[first_target] += amount
                    if targets == 2:
                        state[first_target+1] += amount
    found = stop is not None and not state[stop]
    return Result(values if dates else tuple(state), 1 if found else steps,
                  1 if found else None,'FOUND' if found else 'NEVER' if stop is not None else 'UP_TO',{})


def _root_blocked(program, call_spans, values):
    def active(pc):
        _, ((source,), guards, _) = program[pc]
        return values[source] and all(values[v] for v in guards)

    pc = 0
    for start, end in call_spans:
        if any(active(i) for i in range(pc, start+1)):
            return False
        pc = end
    return not any(active(i) for i in range(pc, len(program)))


def stabilized_root_zero(word, values, stop):
    """Return whether a positive D0 reader reaches zero at the first root boundary, or None."""
    if getattr(word, 'syntax', None) is not None:
        if not values[0]:
            return False
    else:
        program = word.program
        if _root_blocked(program, word.call_spans, values):
            return False
        if word.call_spans != ((0, len(program)),):
            if any(row is not None and stop in row[0] for _, row in program):
                return None
            return False
    # A lone call exhausts the root timer or leaves its guard at zero.
    return run_word(word, values, 1, stop, dates=True).status == 'FOUND'


def _mass_plan(events, width):
    active = guards = 0
    for _, row in events:
        if row is not None:
            active |= 1 << row[0][0]
            guards |= _mask(row[1])
    arcs = [(row[0][0], _mask(row[2]) & active) for _, row in events if row is not None]
    if any(targets.bit_count() > 1 for _, targets in arcs):
        reach = [0]*width
        for source, targets in arcs:
            reach[source] |= targets
        coordinates = tuple(_bits(active))
        for v in coordinates:
            bit, following = 1 << v, reach[v]
            for source in coordinates:
                if reach[source] & bit:
                    reach[source] |= following
        # Edges inside an SCC force equal weights. A fan-out into that
        # SCC would increase mass. Otherwise give each SCC the maximum
        # of 1 and its external row weight sums in reverse DAG order.
        if any(any(reach[v] >> source & 1 for v in _bits(targets))
               for source, targets in arcs if targets.bit_count() > 1):
            return None
    # Use exact integers for sources and Boolean bits for other guards.
    # No remaining coordinate is read, so its additions can be erased.
    kinds = bytes(1 if active >> v & 1 else 2 if guards >> v & 1 else 0 for v in range(width))
    return _short_tape(events), kinds


def _mass_add(state, kinds, v, amount):
    kind = kinds[v]
    if kind == 1:
        state[v] += amount
    elif kind:
        state[v] = 1


def _mass_compact(state, kinds):
    return sum(max(1, value.bit_length()) for value, kind in zip(state, kinds) if kind == 1) <= 1 << 18


def _mass_child(body, state, kinds, credits, remaining, guard):
    checkpoint = state.copy() if remaining >= 8 and _mass_compact(state, kinds) else None
    power, period = 1, 0
    while remaining:
        if not _mass_pass(body, state, kinds, credits):
            return None
        remaining -= 1
        if guard >= 0 and not state[guard]:
            break
        if checkpoint is not None:
            period += 1
            if state == checkpoint:
                # The guard was positive at every boundary of this period.
                remaining %= period
                checkpoint = None
            elif power == 1024:
                checkpoint = None
            elif power == period:
                checkpoint = state.copy() if _mass_compact(state, kinds) else None
                power <<= 1
                period = 0
    return remaining


def _mass_pass(tape, state, kinds, credits):
    credits[0] -= 1
    for op in tape:
        credits[0] -= 1 if op[0] else len(op[1])
        if credits[0] < 0:
            return False
        if not op[0]:
            for (source,), guards, targets in op[1]:
                amount = state[source]
                if amount and (not guards or state[guards[0]] and (len(guards) == 1 or state[guards[1]])):
                    state[source] = 0
                    for v in targets:
                        _mass_add(state, kinds, v, amount)
            continue
        _, timer, guard, counter, body, _ = op
        amount = state[timer]
        if amount and (guard < 0 or state[guard]):
            remaining = _mass_child(body, state, kinds, credits, amount, guard)
            if remaining is None:
                return False
            paid = amount-remaining
            # The codec reserves the timer and counter throughout the body.
            state[timer] = remaining
            if counter >= 0:
                _mass_add(state, kinds, counter, paid)
    return credits[0] >= 0


def bounded_mass_root_zero(word, values, stop):
    """Return the first zero, -1 for a proved repeat, or None on decline."""
    if word.width > 64 or len(word.program) > 256:
        return None
    pool = word.pool
    plans = getattr(pool, '_hierarchy_mass_plans', None)
    if plans is None:
        plans = pool._hierarchy_mass_plans = {}
        if (journal := pool._journal) is not None:
            journal.retained += plans.__sizeof__()
    if word in plans:
        plan = plans[word]
    else:
        plan = _mass_plan(word.program, word.width)
        if len(plans) < 64:
            before = plans.__sizeof__()
            plans[word] = plan
            if (journal := pool._journal) is not None:
                from d0_journal import runtime_bytes

                journal.retained += (plans.__sizeof__()-before+
                                     runtime_bytes(plan, tuple(row for _, row in word.program)))
    if plan is None:
        return None
    tape, kinds = plan
    if not _mass_compact(values, kinds):
        return None
    state = [value if kind == 1 else int(kind == 2 and bool(value)) for value, kind in zip(values, kinds)]
    checkpoint = state.copy()
    power, period = 1, 0
    credits = [8192]
    for elapsed in range(1, 1025):
        if not _mass_pass(tape, state, kinds, credits):
            return None
        if not state[stop]:
            return elapsed
        if checkpoint is not None:
            period += 1
            if state == checkpoint:
                return -1
            if power == period:
                checkpoint = state.copy() if _mass_compact(state, kinds) else None
                power <<= 1
                period = 0
    return None


def run_word(word, values, steps, stop=None, *, dates=False):
    """Run a validated call word, observing STOP at its own pass boundaries."""
    if stop is not None and not values[stop]:
        return Result(values, 0, 0, 'FOUND', {})
    journal = word.pool._journal
    volatile = journal is not None and not journal.persist
    if (syntax := getattr(word, 'syntax', None)) is not None:
        # The general tape learns a reusable child when its body fits the
        # link limit. Keep doing so in pools that can later be saved.
        if steps and (volatile or (2*syntax[0]-1 > _CHILD_LINK_EVENTS and
                                   (word, 0) not in word.pool._child_plans)):
            return _private_chain(syntax, values, steps, stop, dates=dates)
        if not steps and not dates:
            return Result(values, 0, None, 'UP_TO', {})
    if dates and not any(row is not None and stop in row[0] for _, row in word.program):
        return Result(values, steps, None, 'NEVER', {})
    if not steps:
        return Result(values, 0, None, 'UP_TO', {})
    single = word.call_spans == ((0, len(word.program)),)
    if single:
        timer, guard, _ = word.program[0][1]
        if not values[timer[0]] or guard and not values[guard[0]]:
            return Result(values, steps, None, 'NEVER' if stop is not None else 'UP_TO', {})
    tape = word._hierarchy
    # A public pool can be saved later. The narrow non-volatile path only
    # accepts calls that the ordinary engine runs without learning facts.
    if (tape is None and steps <= _MAX_STEPS and not dates and word.depth <= _MAX_DEPTH and
            word.width <= _MAX_WIDTH and len(word.program) <= _MAX_EVENTS and
            (volatile or steps == 1 and word.depth == 1)):
        if (result := _run_short(word, word.program, values, steps, stop, single, not volatile)) is not None:
            return result
    date_bound = False
    horizon = steps
    if dates and not (single and word.calls == 1):
        simple = False
        if steps >= 8:
            proof = _date_dag_bound(word)
            if proof is not None and (proof >> 1) <= steps:
                date_bound = True
                simple = proof & 1
                if simple:
                    steps = proof >> 1
        if not simple:
            if not date_bound and not word.deltas and steps >= 2:
                from hierarchy_support import first_zero as first_support_zero

                date = first_support_zero(word, values, stop, steps)
                if date is not None:
                    return (Result(values, date, date, 'FOUND', {}) if date >= 0 else
                            Result(values, steps, None, 'NEVER', {}))
            # Preserve projection and solver admission at the original T. A
            # child can form a huge unrelated output in one root pass.
            result = _projected_date(word, values, steps, stop)
            if result is not None:
                if date_bound and not result.terminated:
                    return Result(values, horizon, None, 'NEVER', result.stats)
                return result
    recount = False
    if tape is None:
        tape = word._hierarchy = _tape(word.program)
        short = word._hierarchy_short
        word._hierarchy_short = None
        if (journal := word.pool._journal) is not None:
            from d0_journal import runtime_bytes
            detached = (word, word.pool, *(row for _, row in word.program))
            journal.retained += runtime_bytes(tape, detached)
            if short:
                owner = short[1]
                if owner is not None and owner() is journal:
                    journal.retained -= runtime_bytes(short, detached)
                else:
                    recount = True
    state = list(values)
    root = _LevelRun(tape[0], steps, stop, dates)
    if recount:
        from d0_journal import restored_bytes

        try:
            elapsed, found, never = _drive(tape, word, state, root)
        finally:
            journal.retained = restored_bytes(word.pool)
    else:
        elapsed, found, never = _drive(tape, word, state, root)
    if date_bound and not found:
        elapsed, never = horizon, True
    return Result(tuple(state), elapsed, elapsed if found else None,
                  'FOUND' if found else 'NEVER' if never else 'UP_TO', {})
