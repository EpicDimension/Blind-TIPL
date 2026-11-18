"""Signed affine intervals across ordered calls with feedback."""

from dataclasses import dataclass

from l0_generic import one_pass


class _Declined(Exception):
    pass


@dataclass(frozen=True, slots=True)
class FeedbackPrefix:
    steps: int


@dataclass(frozen=True, slots=True)
class _Call:
    timer: int
    guard: int | None
    counter: int | None
    body: tuple
    touched: tuple
    flat: bool


def _prepare(events):
    stack = [(None, [], set())]
    for tag, row in events:
        if tag == 1:
            if len(stack) == 9:
                return None
            stack.append((row, [], set()))
        elif tag == 0:
            stack[-1][1].append(row)
            stack[-1][2].update(v for role in row for v in role)
        else:
            (timer, guards, targets), rows, touched = stack.pop()
            body = tuple(rows)
            stack[-1][1].append(_Call(timer[0], guards[0] if guards else None, targets[0] if targets else None,
                                      body, tuple(sorted(touched)), all(type(op) is tuple for op in body)))
            stack[-1][2].update(touched)
            stack[-1][2].update((*timer, *guards, *targets))
    return tuple(stack[0][1])


class _Replay:
    __slots__ = ('values', 'rates', 'last', 'work')

    def __init__(self, values, rates, last):
        self.values, self.rates, self.last = list(values), list(rates), last
        self.work = 2048

    def _spend(self, cost):
        self.work -= cost
        if self.work < 0:
            raise _Declined

    def _fence(self, offset, rate):
        if rate < 0:
            self.last = min(self.last, offset//-rate)

    def _positive(self, offset, rate):
        if offset:
            self._fence(offset-1, rate)
            return True
        if rate:
            self.last = 0
        return False

    def _row(self, row):
        values, rates = self.values, self.rates
        sources, guards, targets = row
        for guard in guards:
            if not self._positive(values[guard], rates[guard]):
                return
        a = sources[0]
        if len(sources) == 2:
            b = sources[1]
            if values[b] < values[a] or values[b] == values[a] and rates[b] < rates[a]:
                a, b = b, a
            self._fence(values[b]-values[a], rates[b]-rates[a])
        amount, slope = values[a], rates[a]
        for v in sources:
            values[v] -= amount
            rates[v] -= slope
        for v in targets:
            values[v] += amount
            rates[v] += slope

    def _translate(self, call, quota, quota_rate, split=False):
        """Prove constant displacement through the budget or a guard cut."""
        rows = call.body
        self._spend(2*len(rows))
        values, rates = self.values, self.rates
        once = values.copy()
        one_pass(rows, once)
        motion = tuple(b-a for a, b in zip(values, once))
        offsets, outer, inner = values.copy(), rates.copy(), list(motion)
        last = self.last
        g = call.guard
        paid, paid_rate = quota, quota_rate
        if not split and g is not None and motion[g] < 0:
            drain = -motion[g]
            cutoff, rest = divmod(values[g], drain)
            cutoff_rate, change = divmod(rates[g], drain)
            if not rest and not change:
                if (cutoff, cutoff_rate) < (paid, paid_rate):
                    paid, cutoff = cutoff, paid
                    paid_rate, cutoff_rate = cutoff_rate, paid_rate
                difference = cutoff_rate-paid_rate
                if difference < 0:
                    last = min(last, (cutoff-paid)//-difference)
                if paid_rate < 0:
                    last = min(last, (paid-1)//-paid_rate)

        def hold(a, b, c):
            nonlocal last
            if c < 0:
                a += c*(paid-1)
                b += c*paid_rate
            if a < 0:
                return False
            if b < 0:
                last = min(last, a//-b)
            return True

        constraints = [] if split else None

        def fence(a, b, c):
            if constraints is None:
                return hold(a, b, c)
            if a < 0:
                return False
            constraints.append((a, b, c))
            return True

        if g is not None and not fence(offsets[g]-1, outer[g], inner[g]):
            return None
        for sources, guards, targets in rows:
            for g in guards:
                a, b, c = offsets[g], outer[g], inner[g]
                if not a:
                    if not fence(a, b, c) or not fence(-a, -b, -c):
                        return None
                    break
                if not fence(a-1, b, c):
                    return None
            else:
                a = sources[0]
                if len(sources) == 2:
                    b = sources[1]
                    if (offsets[b], inner[b], outer[b]) < (offsets[a], inner[a], outer[a]):
                        a, b = b, a
                    if not fence(offsets[b]-offsets[a], outer[b]-outer[a], inner[b]-inner[a]):
                        return None
                amount, rate, increment = offsets[a], outer[a], inner[a]
                for v in sources:
                    offsets[v] -= amount
                    outer[v] -= rate
                    inner[v] -= increment
                for v in targets:
                    offsets[v] += amount
                    outer[v] += rate
                    inner[v] += increment
        if outer != rates or tuple(inner) != motion or offsets != once:
            return None
        if constraints is not None:
            limits = [(quota, quota_rate)]
            for a, b, c in constraints:
                if c < 0:
                    drift, residue = divmod(b, -c)
                    if not residue:
                        limits.append((a//-c+1, drift))
            paid, paid_rate = min(limits)
            if (not hold(paid-1, paid_rate, 0) or
                    any(not hold(a-paid, b-paid_rate, 0) for a, b in limits) or
                    any(not hold(*predicate) for predicate in constraints)):
                return None
        self.last = last
        for v, amount in enumerate(motion):
            if amount:
                values[v] += paid*amount
                rates[v] += paid_rate*amount
        return paid, paid_rate

    def _tranches(self, call, quota, slope):
        """Try a small number of proved inner policy changes."""
        values, rates, last = self.values.copy(), self.rates.copy(), self.last
        paid = paid_rate = 0
        guard = call.guard
        try:
            for _ in range(3):
                if guard is not None and not self._positive(self.values[guard], self.rates[guard]):
                    return paid, paid_rate
                remaining, change = quota-paid, slope-paid_rate
                if not self._positive(remaining, change):
                    return paid, paid_rate
                segment = self._translate(call, remaining, change, split=True)
                if segment is None:
                    break
                amount, rate = segment
                paid += amount
                paid_rate += rate
                if (paid, paid_rate) == (quota, slope):
                    return paid, paid_rate
                if guard is not None and not self._positive(self.values[guard], self.rates[guard]):
                    return paid, paid_rate
                if not self._positive(quota-paid, slope-paid_rate):
                    return paid, paid_rate
                self.run(call.body)
                paid += 1
            if (paid, paid_rate) == (quota, slope):
                return paid, paid_rate
        except _Declined:
            pass
        self.values[:], self.rates[:], self.last = values, rates, last
        return None

    def _call(self, call):
        values, rates = self.values, self.rates
        timer, guard, counter = call.timer, call.guard, call.counter
        quota, slope = values[timer], rates[timer]
        paid, paid_rate, seen = 0, 0, None
        while quota != paid or slope:
            if guard is not None and not self._positive(values[guard], rates[guard]):
                break
            remaining = quota-paid
            if not self._positive(remaining, slope):
                break
            if not call.body:
                paid, paid_rate = quota, slope
                break
            if not paid and call.flat and quota >= 4:
                translation = self._translate(call, quota, slope)
                if translation is None and quota > 16:
                    translation = self._tranches(call, quota, slope)
                if translation is not None:
                    paid, paid_rate = translation
                    break
            if remaining > 4 or slope:
                if seen is None:
                    seen = {}
                key = tuple((values[v], rates[v]) for v in call.touched)
                previous = seen.get(key)
                if previous is not None:
                    period = paid-previous
                    if slope % period:
                        raise _Declined
                    for _ in range(remaining % period):
                        self.run(call.body)
                    paid, paid_rate = quota, slope
                    break
                seen[key] = paid
            if paid == 16:
                raise _Declined
            self.run(call.body)
            paid += 1
        values[timer] -= paid
        rates[timer] -= paid_rate
        if counter is not None:
            values[counter] += paid
            rates[counter] += paid_rate
        return paid, paid_rate

    def run(self, operations, payments=None):
        self._spend(len(operations))
        for operation in operations:
            if type(operation) is tuple:
                self._row(operation)
            else:
                paid = self._call(operation)
                if payments is not None:
                    payments.append(paid)


def _body(word, group):
    cache = getattr(word.pool, '_hierarchy_feedback_ray', None)
    if cache is None:
        cache = word.pool._hierarchy_feedback_ray = {}
    key = word, id(group)
    if key in cache:
        return cache[key]
    if len(cache) >= 48:
        return None
    events = []
    for op in group.operations:
        if hasattr(op, 'start'):
            events.extend(word.program[op.start:op.end])
        else:
            events.extend((0, row) for row in op.rows)
        if len(events) > 256:
            return None
    result = _prepare(events)
    cache[key] = result
    return result


def _periodic_block(body, state, phases, horizon, stop, dates, zero):
    """Prove a translation over the same ordered block at successive offsets."""
    period = len(phases)
    repeats = horizon//period
    if repeats < 2:
        return None
    slope = [b-a for a, b in zip(state, phases[-1])]
    replay = _Replay(state, slope, repeats-1)
    readers = []
    try:
        for expected in phases:
            replay.run(body)
            if replay.values != expected:
                return None
            if stop is not None:
                readers.append((expected[stop], replay.rates[stop]))
    except _Declined:
        return None
    count = replay.last+1
    if count < 2 or replay.rates != slope or any(
            x+count*d < 0 for x,d in zip(state,slope) if d < 0):
        return None
    first = None
    for phase, (offset, rate) in enumerate(readers, 1):
        if rate < 0:
            repeat, remainder = divmod(offset, -rate)
            if not remainder and repeat < count:
                hit = repeat*period+phase
                if first is None or hit < first:
                    first = hit
    if first is not None:
        if dates:
            return first, None, True
        repeat, phase = divmod(first-1, period)
        answer = _Replay([x+repeat*d for x, d in zip(state, slope)], zero, 0)
        try:
            for _ in range(phase+1):
                answer.run(body)
        except _Declined:
            return None
        return first, answer.values, True
    length = count*period
    if dates and length == horizon:
        return length, None, False
    return length, [x+count*d for x, d in zip(state, slope)], False


def feedback_ray(word, group, values, horizon, stop, dates, exact_pass):
    if horizon < 64 or len(values) > 128:
        return None
    body = _body(word, group)
    if body is None:
        return None
    state, elapsed = list(values), 0
    zero = (0,)*len(values)
    jumped, bridges = False, 0
    phases = [] if horizon >= 128 and len(values) <= 64 else None
    origin = None
    for _ in range(8):
        remaining = horizon-elapsed
        exact = _Replay(state, zero, 0)
        try:
            exact.run(body)
        except _Declined:
            if phases is not None:
                phases.clear()
            if not jumped or bridges == 2:
                break
            exact_pass(state)
            bridges += 1
            elapsed += 1
            found = stop is not None and not state[stop]
        else:
            slope = [b-a for a, b in zip(state, exact.values)]
            length = 1
            if remaining > 1:
                replay = _Replay(state, slope, remaining-1)
                try:
                    replay.run(body)
                except _Declined:
                    pass
                else:
                    if replay.rates == slope and replay.values == exact.values:
                        length = replay.last+1
            found = False
            if stop is not None and slope[stop] < 0:
                hit, rest = divmod(state[stop], -slope[stop])
                if not rest and 0 < hit <= length:
                    length, found = hit, True
            if phases is not None:
                if length != 1 or found:
                    phases.clear()
                else:
                    if not phases:
                        origin = state
                    phases.append(exact.values)
                    period = len(phases)
                    # Reuse the exact passes already paid by the one-step ray.
                    # A translating boundary may make a zero coordinate positive.
                    if period >= 2 and any(a != p and a == b
                                           for a, p, b in zip(origin, phases[0], exact.values)):
                        prefix = elapsed+1-period
                        lifted = _periodic_block(body, origin, phases, horizon-prefix, stop, dates, zero)
                        if lifted is not None:
                            length, landed, found = lifted
                            elapsed = prefix+length
                            if found or elapsed == horizon:
                                if not dates:
                                    values[:] = landed
                                return elapsed, found, False
                            values[:] = landed
                            return FeedbackPrefix(elapsed)
            elapsed += length
            if length == 1:
                state = exact.values
            else:
                jumped = True
                if not dates or not found and elapsed < horizon:
                    state = [x+length*d for x, d in zip(state, slope)]
        if found or elapsed == horizon:
            if not dates:
                values[:] = state
            return elapsed, found, False
    if jumped:
        values[:] = state
        return FeedbackPrefix(elapsed)
    return None
