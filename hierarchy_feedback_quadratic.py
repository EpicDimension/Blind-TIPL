"""Signed quadratic trajectories through ordered feedback calls."""

from hierarchy_feedback_ray import FeedbackPrefix, _Declined, _Replay, _body
from l0_linear import _polynomial_first


_ZERO = (0, 0, 0)


def _add(a, b):
    return a[0]+b[0], a[1]+b[1], a[2]+b[2]


def _sub(a, b):
    return a[0]-b[0], a[1]-b[1], a[2]-b[2]


def _times(a, n):
    return a[0]*n, a[1]*n, a[2]*n


class _ReplayQuadratic:
    __slots__ = ('values', 'last', 'work')

    def __init__(self, values, last, work=2048):
        self.values, self.last, self.work = list(values), last, work

    def _fence(self, value, relation):
        failure = _polynomial_first(*value, relation)
        if failure is not None:
            self.last = min(self.last, failure-1)
            if self.last < 0:
                raise _Declined

    def _positive(self, value):
        positive = bool(value[0])
        self._fence(value, 'GT' if positive else 'EQ')
        return positive

    def _row(self, row):
        sources, guards, targets = row
        state = self.values
        for g in guards:
            if not self._positive(state[g]):
                return
        a = sources[0]
        if len(sources) == 2:
            b = sources[1]
            if state[b] < state[a]:
                a, b = b, a
            self._fence(_sub(state[b], state[a]), 'GE')
        amount = state[a]
        for v in sources:
            state[v] = _sub(state[v], amount)
        for v in targets:
            state[v] = _add(state[v], amount)

    def _translate(self, call, quota):
        body = call.body
        self.work -= 2*len(body)
        if self.work < 0:
            raise _Declined
        state = self.values
        once = _ReplayQuadratic(state, self.last, len(body))
        try:
            once.run(body)
        except _Declined:
            return None
        delta = [_sub(b, a) for a, b in zip(state, once.values)]
        if any(b or c for _, b, c in delta):
            return None
        motion = tuple(a for a, _, _ in delta)
        outer, inner = state.copy(), list(motion)
        fences = _ReplayQuadratic((), once.last, 0)
        guard = call.guard
        paid = quota
        try:
            if guard is not None and motion[guard] < 0:
                drain = -motion[guard]
                terms = tuple(divmod(coefficient, drain) for coefficient in state[guard])
                if not any(rest for _, rest in terms):
                    cutoff = tuple(coefficient for coefficient, _ in terms)
                    paid, other = sorted((quota, cutoff))
                    fences._fence(_sub(other, paid), 'GE')
            fences._fence(paid, 'GT')
            last_inner = paid[0]-1, paid[1], paid[2]

            def inner_fence(value, rate, relation):
                fences._fence(value, relation)
                if rate:
                    fences._fence(_add(value, _times(last_inner, rate)), relation)

            if guard is not None:
                inner_fence(outer[guard], inner[guard], 'GT')
            for sources, guards, targets in body:
                for g in guards:
                    inner_fence(outer[g], inner[g], 'GT' if outer[g][0] else 'EQ')
                    if not outer[g][0]:
                        break
                else:
                    a = sources[0]
                    if len(sources) == 2:
                        b = sources[1]
                        if (outer[b][0], inner[b], *outer[b][1:]) < (outer[a][0], inner[a], *outer[a][1:]):
                            a, b = b, a
                        inner_fence(_sub(outer[b], outer[a]), inner[b]-inner[a], 'GE')
                    amount, rate = outer[a], inner[a]
                    for v in sources:
                        outer[v], inner[v] = _sub(outer[v], amount), inner[v]-rate
                    for v in targets:
                        outer[v], inner[v] = _add(outer[v], amount), inner[v]+rate
        except _Declined:
            return None
        if outer != once.values or tuple(inner) != motion:
            return None
        self.last = fences.last
        for v, amount in enumerate(motion):
            if amount:
                state[v] = _add(state[v], _times(paid, amount))
        return paid

    def _call(self, call):
        state = self.values
        timer, guard, counter = call.timer, call.guard, call.counter
        quota = state[timer]
        if not self._positive(quota) or guard is not None and not self._positive(state[guard]):
            return
        paid = None
        if not call.body:
            paid = quota
        elif call.flat and (quota[0] >= 4 or quota[1:] != (0, 0)):
            paid = self._translate(call, quota)
        if paid is None:
            count = 0
            while self._positive(_sub(quota, (count, 0, 0))):
                if guard is not None and not self._positive(state[guard]):
                    break
                if count == 16:
                    raise _Declined
                self.run(call.body)
                count += 1
            paid = count, 0, 0
        state[timer] = _sub(state[timer], paid)
        if counter is not None:
            state[counter] = _add(state[counter], paid)

    def run(self, operations):
        self.work -= len(operations)
        if self.work < 0:
            raise _Declined
        for operation in operations:
            if type(operation) is tuple:
                self._row(operation)
            else:
                self._call(operation)


def _once(body, state, zero):
    exact = _Replay(state, zero, 0)
    try:
        exact.run(body)
    except _Declined:
        return None
    return exact.values


def feedback_quadratic(word, group, values, horizon, stop, dates, exact_pass):
    if horizon < 32:
        return None
    body = _body(word, group)
    if body is None:
        return None
    state, elapsed = list(values), 0
    zero = (0,)*len(state)
    jumped, bridges = False, 0
    for _ in range(8):
        remaining = horizon-elapsed
        one = _once(body, state, zero)
        if one is None:
            if not jumped or bridges == 2:
                break
            exact_pass(state)
            bridges += 1
            elapsed += 1
            if elapsed == horizon or stop is not None and not state[stop]:
                if not dates:
                    values[:] = state
                return elapsed, stop is not None and not state[stop], False
            continue
        if remaining == 1 or stop is not None and not one[stop]:
            if not dates:
                values[:] = one
            return elapsed+1, stop is not None and not one[stop], False
        two = _once(body, one, zero)
        if two is None:
            state, elapsed = one, elapsed+1
            continue
        if remaining == 2 or stop is not None and not two[stop]:
            if not dates:
                values[:] = two
            return elapsed+2, stop is not None and not two[stop], False
        slope = [b-a for a, b in zip(state, one)]
        bend = [c-b-d for b, c, d in zip(one, two, slope)]
        if not jumped and not any(bend):
            break
        proof = _ReplayQuadratic(zip(state, slope, bend), remaining-1)
        length = 0
        try:
            proof.run(body)
        except _Declined:
            pass
        else:
            if all((b, d+e, e) == actual for b, d, e, actual in zip(one, slope, bend, proof.values)):
                length = proof.last+1
        if length <= 2:
            state, elapsed = two, elapsed+2
            continue
        jumped = True
        first = (_polynomial_first(state[stop], slope[stop], bend[stop], 'STOP')
                 if stop is not None else None)
        found = first is not None and first <= length
        if found:
            length = first
        elapsed += length
        if not dates or not found and elapsed < horizon:
            pairs = length*(length-1)//2
            state = [x+length*d+pairs*e for x, d, e in zip(state, slope, bend)]
        if found or elapsed == horizon:
            if not dates:
                values[:] = state
            return elapsed, found, False
    if jumped:
        values[:] = state
        return FeedbackPrefix(elapsed)
    return None
