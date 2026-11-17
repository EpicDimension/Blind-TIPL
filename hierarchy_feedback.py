"""Lower periodic feedback while preserving original CALL cuts."""

from dataclasses import dataclass, field

from hierarchy_clock import _Program, _mask
from hierarchy_feedback_ray import FeedbackPrefix, feedback_ray
from hierarchy_feedback_split import run_projected_feedback
from l0_generic import one_pass


_MAX_EVENTS = 256
_MAX_ROWS = 256
_MAX_TRACE_ROWS = 768
_MAX_UNITS = 8
_RAY_ONLY = object()


@dataclass(frozen=True, slots=True)
class _Block:
    rows: tuple
    projected: tuple


@dataclass(frozen=True, slots=True)
class _Call:
    timer: int
    guard: int | None
    counter: int | None
    debit: tuple
    operations: tuple


@dataclass(slots=True)
class _Payments:
    width: int
    units: dict = field(default_factory=dict)

    def debit(self, header, amount, full, rows):
        timer, _, counter = header
        if full:
            rows.append((timer, (), counter))
            return True
        if amount not in self.units:
            if len(self.units) >= _MAX_UNITS:
                return False
            self.units[amount] = self.width+1+len(self.units)
        unit = self.units[amount]
        rows.extend((((timer[0], unit), (), (*counter, self.width)), ((self.width,), (), (unit,))))
        return True

    def initial(self):
        return (0, *self.units) if self.units else ()


def _trace(operations, values, payments, rows):
    for operation in operations:
        if isinstance(operation, _Block):
            rows.extend(operation.rows)
            if len(rows) > _MAX_ROWS:
                return False
            one_pass(operation.projected, values)
        else:
            timer, guard, counter = operation.timer, operation.guard, operation.counter
            quota = values[timer]
            if not quota or guard is not None and not values[guard]:
                continue
            elapsed = 0
            while elapsed < quota and (guard is None or values[guard]):
                if elapsed >= _MAX_ROWS or not _trace(operation.operations, values, payments, rows):
                    return False
                elapsed += 1
            values[timer] -= elapsed
            if counter is not None:
                values[counter] += elapsed
            if not payments.debit(operation.debit, elapsed, elapsed == quota, rows) or len(rows) > _MAX_ROWS:
                return False
    return True


@dataclass(slots=True)
class _Schedule:
    prefix: tuple
    cycle: tuple
    initial: tuple
    first_zero: tuple
    compiled: dict = field(default_factory=dict)

    def macro(self, pool, width, stop):
        if stop in self.compiled:
            return self.compiled[stop]
        alive = width if stop is not None and len(self.cycle) > 1 else None
        if stop is not None and alive is None:
            base = self.macro(pool, width, None)
            if base is None:
                return None
            program = base[0]
        else:
            rows = []
            for phase in self.cycle:
                rows.extend(phase)
                if alive is not None:
                    # The unit flag remembers the first zero at a full root pass.
                    rows.extend((((alive,), (stop,), (alive+1,)), ((alive,), (), ()),
                                 ((alive+1,), (), (alive,))))
            if len(rows) > _MAX_ROWS:
                return None
            program = _Program.prepare(pool, ((0, row) for row in rows)) if rows else None
        probe = None
        if stop is not None and program is not None:
            observed = stop if alive is None else alive
            index = program.indices.get(observed)
            if index is not None and program.analysis.recipe._routes[index] is not None:
                probe = program.observe(observed)
        result = program, probe, alive
        if len(self.compiled) < 4:
            self.compiled[stop] = result
        return result


@dataclass(slots=True)
class _Feedback:
    pool: object
    width: int
    coordinates: tuple
    operations: tuple
    flags: tuple
    work: int
    last: tuple | None = None

    def schedule(self, values):
        state = [values[v] for v in self.coordinates]
        for v in self.flags:
            state[v] = int(bool(state[v]))
        initial = tuple(state)
        if self.last is not None and initial == self.last[0]:
            return self.last[1]
        payments = _Payments(self.width)
        seen, phases = {}, []
        retained = 0
        for _ in range(min(128, 8192//self.work)+1):
            if any(value.bit_length() > 1024 for value in state):
                return None
            key = tuple(state)
            prior = seen.get(key)
            if prior is not None:
                first_zero = [None]*len(state)
                pending = list(range(len(state)))
                for at, boundary in enumerate(seen):
                    for v in pending:
                        if not boundary[v]:
                            first_zero[v] = at
                    pending = [v for v in pending if first_zero[v] is None]
                    if not pending:
                        break
                result = _Schedule(tuple(phases[:prior]), tuple(phases[prior:]), payments.initial(),
                                   tuple(first_zero))
                self.last = initial, result
                return result
            seen[key] = len(phases)
            rows = []
            if not _trace(self.operations, state, payments, rows):
                break
            retained += len(rows)
            if retained > _MAX_TRACE_ROWS:
                break
            phases.append(tuple(rows))
            for v in self.flags:
                state[v] = int(bool(state[v]))
        if all(x.bit_length() <= 512 for x in initial):
            self.last = initial, None
        return None

    def _date(self, state, schedule, horizon, stop):
        for at, phase in enumerate(schedule.prefix[:horizon], 1):
            one_pass(phase, state)
            if not state[stop]:
                return at, False
        start = len(schedule.prefix)
        if horizon <= start:
            return None, False
        period = len(schedule.cycle)
        rounds, tail = divmod(horizon-start, period)
        if not rounds:
            for at, phase in enumerate(schedule.cycle[:tail], start+1):
                one_pass(phase, state)
                if not state[stop]:
                    return at, False
            return None, False
        macro = schedule.macro(self.pool, len(state), stop)
        if macro is None:
            return None
        _, probe, alive = macro
        if probe is None:
            return None, True
        local = probe.entry(state if alive is None else (*state, 1, 0))
        zero = probe.analysis.first_zero_until(local, rounds, probe.variable)
        hit = zero.status == 'FOUND'
        if hit and period == 1:
            return start+zero.steps, False
        if zero.status == 'NEVER':
            return None, True
        if not hit and not tail:
            return None, False
        before = zero.steps-1 if hit else rounds
        if before:
            for v, value in zip(probe.coordinates, probe.advance(local, before)):
                if v < len(state):
                    state[v] = value
        start += before*period
        for at, phase in enumerate(schedule.cycle if hit else schedule.cycle[:tail], start+1):
            one_pass(phase, state)
            if not state[stop]:
                return at, False
        return None if hit else (None, False)

    def _apply(self, state, schedule, horizon):
        for phase in schedule.prefix[:horizon]:
            one_pass(phase, state)
        if horizon <= len(schedule.prefix):
            return True
        period = len(schedule.cycle)
        rounds, tail = divmod(horizon-len(schedule.prefix), period)
        if rounds == 1:
            for phase in schedule.cycle:
                one_pass(phase, state)
        elif rounds:
            macro = schedule.macro(self.pool, len(state), None)
            if macro is None:
                return False
            program = macro[0]
            if program is not None:
                result = program.analysis.apply(program.entry(state), rounds)
                for v, value in zip(program.coordinates, result):
                    state[v] = value
        for phase in schedule.cycle[:tail]:
            one_pass(phase, state)
        return True

    def run(self, values, horizon, stop, dates):
        schedule = self.schedule(values)
        if schedule is None:
            return None
        first, never = None, False
        projected = stop in self.coordinates
        if projected:
            first = schedule.first_zero[self.coordinates.index(stop)]
            never = first is None
            if first is not None and first > horizon:
                first = None
            if dates:
                return (horizon if first is None else first), first is not None, never
        state = [*values, *schedule.initial]
        if stop is not None and not projected:
            date = self._date(state if dates else state.copy(), schedule, horizon, stop)
            if date is None:
                return None
            first, never = date
        actual = horizon if first is None else first
        if not dates:
            if not self._apply(state, schedule, actual):
                return None
            values[:] = state[:self.width]
        return actual, first is not None, never


def _events(word, group):
    calls = {at: call for at, call, _ in group.activation}
    events, bodies = [], []
    root_reads = root_writes = 0
    for at, operation in enumerate(group.operations):
        call = calls.get(at)
        if call is None:
            rows = operation.rows
            events.extend((0, row) for row in rows)
            for sources, guards, targets in rows:
                root_reads |= _mask(sources+guards)
                root_writes |= _mask(sources+targets)
        else:
            events.extend(word.program[call.start:call.end])
            _, (sources, guards, targets) = word.program[call.start]
            root_reads |= _mask(sources+guards)
            root_writes |= _mask(sources+targets)
            bodies.append((call.start+1, call.end-1))
        if len(events) > _MAX_EVENTS:
            return None
    sibling_reads = sibling_writes = 0
    for begin, end in bodies:
        reads = writes = 0
        for tag, row in word.program[begin:end]:
            if tag != 2:
                sources, guards, targets = row
                reads |= _mask(sources+guards)
                writes |= _mask(sources+targets)
        if writes & (root_reads | sibling_reads) or reads & (root_writes | sibling_writes):
            return events
        sibling_reads |= reads
        sibling_writes |= writes
    return None


def _prepare(word, group):
    events = _events(word, group)
    if events is None:
        return None
    # Timers and guard signs fix every cut. Keep all rows that can affect
    # those values at any later boundary, including within a nested CALL.
    live, links = 0, []
    for tag, row in events:
        if tag != 2:
            s, g, t = row
            reads = _mask(s+g)
            if tag == 1:
                live |= reads
            links.append((_mask(s+t), reads))
    while True:
        next_live = live
        for writes, reads in links:
            if writes & next_live:
                next_live |= reads
        if live == next_live:
            break
        live = next_live
    coordinates = tuple(v for v in range(word.width) if live >> v & 1)
    if len(coordinates) > 32:
        return _RAY_ONLY
    indices = {v: i for i, v in enumerate(coordinates)}
    exact = 0
    stack = [(None, [], [], [])]
    for tag, row in events:
        header, operations, ordinary, projected = stack[-1]
        if tag == 0:
            ordinary.append(row)
            s, g, t = row
            if live & _mask(s+t):
                exact |= _mask(s)
                projected.append((tuple(indices[v] for v in s), tuple(indices[v] for v in g),
                                  tuple(indices[v] for v in t if v in indices)))
        else:
            if ordinary:
                operations.append(_Block(tuple(ordinary), tuple(projected)))
                ordinary.clear()
                projected.clear()
            if tag == 1:
                stack.append((row, [], [], []))
            else:
                stack.pop()
                (timer,), guard, counter = header
                exact |= 1 << timer
                stack[-1][1].append(_Call(indices[timer], indices[guard[0]] if guard else None,
                                          indices.get(counter[0]) if counter else None,
                                          header, tuple(operations)))
    _, operations, ordinary, projected = stack[0]
    if ordinary:
        operations.append(_Block(tuple(ordinary), tuple(projected)))
    flags = tuple(i for i, v in enumerate(coordinates) if not exact >> v & 1)
    return _Feedback(word.pool, word.width, coordinates, tuple(operations), flags, len(events))


def _feedback_plan(word, group):
    caches = getattr(word.pool, '_hierarchy_feedback', None)
    if caches is None:
        caches = word.pool._hierarchy_feedback = {}, set()
    plans, rejected = caches
    key = word, id(group)
    if key not in plans:
        if key in rejected or len(plans) >= 48:
            return None
        plan = _prepare(word, group)
        if plan is None:
            if len(rejected) < 96:
                rejected.add(key)
            return None
        plans[key] = plan
    return plans[key]


def run_feedback_group(word, group, values, horizon, stop, dates, exact_pass, scope=None):
    if horizon < 64 or word.width > 128 or not group.activation:
        return None
    plan = _feedback_plan(word, group)
    if plan is None:
        return None
    if plan is not _RAY_ONLY:
        result = plan.run(values, horizon, stop, dates)
        if result is not None:
            return result
    prefer_ray = False
    if len(group.activation) == 1 and len(group.operations) == 2:
        at, call, _ = group.activation[0]
        rows = group.operations[1-at].rows
        prefer_ray = (call.guard is not None and len(rows) == 1 and len(rows[0][0]) == 1 and
                      not rows[0][1] and rows[0][2] == (call.timer,))
    prefix = 0
    solvers = (feedback_ray, run_projected_feedback) if prefer_ray else (run_projected_feedback, feedback_ray)
    for solve in solvers:
        if horizon-prefix < 64:
            break
        result = solve(word, group, values, horizon-prefix, stop, dates, exact_pass)
        if isinstance(result, tuple):
            steps, found, never = result
            return prefix+steps, found, never
        if isinstance(result, FeedbackPrefix):
            prefix += result.steps
    if horizon-prefix >= 64:
        result = run_projected_feedback(word, group, values, horizon-prefix, stop, dates, exact_pass,
                                        ledger_only=True)
        if isinstance(result, tuple):
            steps, found, never = result
            return prefix+steps, found, never
        if isinstance(result, FeedbackPrefix):
            prefix += result.steps
    if horizon-prefix >= 64:
        projected = run_projected_feedback(word, group, values, horizon-prefix, stop, dates, exact_pass,
                                           polynomial=True)
        if isinstance(projected, FeedbackPrefix):
            prefix += projected.steps
        elif projected is not None:
            steps, found, never = projected
            return prefix+steps, found, never
    from hierarchy_feedback_quadratic import feedback_quadratic

    quadratic = feedback_quadratic(word, group, values, horizon-prefix, stop, dates, exact_pass)
    if isinstance(quadratic, FeedbackPrefix):
        prefix += quadratic.steps
    elif quadratic is not None:
        steps, found, never = quadratic
        return prefix+steps, found, never
    if horizon-prefix >= 64:
        from hierarchy_feedback_newton import feedback_newton

        coupled = feedback_newton(word, group, values, horizon-prefix, stop, dates, exact_pass)
        if isinstance(coupled, FeedbackPrefix):
            prefix += coupled.steps
        elif coupled is not None:
            steps, found, never = coupled
            return prefix+steps, found, never
    if horizon-prefix >= 4096:
        from hierarchy_feedback_periodic import feedback_periodic

        periodic = feedback_periodic(word, group, values, horizon-prefix, stop, dates, scope)
        if isinstance(periodic, FeedbackPrefix):
            prefix += periodic.steps
        elif periodic is not None:
            steps, found, never = periodic
            return prefix+steps, found, never
    return FeedbackPrefix(prefix) if prefix else None
