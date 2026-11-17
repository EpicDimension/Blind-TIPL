"""Bounded Newton certificates for hierarchical feedback."""

from dataclasses import dataclass
from math import comb

from hierarchy_feedback_ray import FeedbackPrefix, _Declined, _Replay, _body
from l0_dynamic import DynamicLimits, _Budget, _Exhausted, first_nonpositive
from l0_generic import one_pass


def _add(a, b):
    return tuple(x+y for x, y in zip(a, b))


def _sub(a, b):
    return tuple(x-y for x, y in zip(a, b))


def _offset(c, n):
    return (c[0]+n, *c[1:])


def _shift(c):
    return (*_add(c, c[1:]), c[-1])


def _trim(c):
    end = len(c)
    while end > 1 and not c[end-1]:
        end -= 1
    return c[:end]


def first_zero(c, horizon, budget):
    return first_nonpositive(c, 1, horizon, evaluate=budget.evaluate)


def proof_budget():
    return _Budget(DynamicLimits())


def state_at(curves, at):
    weights = tuple(comb(at, j) for j in range(1, max(map(len, curves))))
    return [c[0]+sum(x*w for x, w in zip(c[1:], weights) if x) if len(c) > 1 else c[0]
            for c in curves]


def exact_sample(body, state, zero):
    replay = _Replay(state, zero, 0)
    replay.run(body)
    return replay.values


class _NewtonReplay:
    __slots__ = ('values', 'last', 'budget', 'zero', 'peak')

    def __init__(self, values, last, budget, peak=None):
        self.values, self.last, self.budget = list(values), last, budget
        self.zero = (0,)*len(values[0])
        self.peak = peak

    def fence(self, c):
        """Keep c nonnegative through the last proposed input boundary."""
        if c[0] < 0:
            raise _Declined
        if not self.last or all(x >= 0 for x in c[1:]):
            return
        cut = first_nonpositive(_trim(_offset(c, 1)), 1, self.last, evaluate=self.budget.evaluate)
        if cut is not None:
            self.last = cut-1

    def positive(self, c):
        if c[0]:
            self.fence(_offset(c, -1))
            return True
        # If c[0..j) vanish, c first becomes nonzero at j.
        for j in range(1, min(len(c), self.last+1)):
            if c[j]:
                self.last = j-1
                break
        return False

    def row(self, row, inner=None, record=None):
        sources, guards, targets = row
        state = self.values
        for g in guards:
            p = state[g]
            if inner is None:
                if not self.positive(p):
                    return
            elif p[0]:
                record.append((_offset(p, -1), inner[g]))
            else:
                record.extend(((p, inner[g]), (tuple(-x for x in p), -inner[g])))
                return
        a = sources[0]
        if len(sources) == 2:
            b = sources[1]
            if inner is None:
                if state[b] < state[a]:
                    a, b = b, a
                self.fence(_sub(state[b], state[a]))
            else:
                if (state[b][0], inner[b], state[b][1:]) < (state[a][0], inner[a], state[a][1:]):
                    a, b = b, a
                record.append((_sub(state[b], state[a]), inner[b]-inner[a]))
        amount = state[a]
        for v in sources:
            state[v] = _sub(state[v], amount)
        for v in targets:
            state[v] = _add(state[v], amount)
        if inner is not None:
            rate = inner[a]
            for v in sources:
                inner[v] -= rate
            for v in targets:
                inner[v] += rate

    def tranche(self, call, remaining):
        """Prove a run of inner passes with constant displacement."""
        self.budget.spend(3*len(call.body)*len(self.zero))
        state = self.values
        literal = [c[0] for c in state]
        once = literal.copy()
        one_pass(call.body, once)
        motion = [y-x for x, y in zip(literal, once)]
        inner = motion.copy()
        constraints = []
        if call.guard is not None:
            g = call.guard
            constraints.append((_offset(state[g], -1), inner[g]))
        self.values = state.copy()
        for row in call.body:
            self.row(row, inner, constraints)
        changed, self.values = self.values, state
        if inner != motion or any(c != _offset(p, dx) for c, p, dx in zip(changed, state, motion)):
            return None
        candidates = [remaining]
        for curve, slope in constraints:
            if slope < 0:
                drain = -slope
                if all(coefficient % drain == 0 for coefficient in curve[1:]):
                    candidates.append((curve[0]//drain+1, *(v//drain for v in curve[1:])))
        paid = min(candidates)
        last = self.last
        try:
            final_tick = _offset(paid, -1)
            self.fence(final_tick)
            for other in candidates:
                if other != paid:
                    self.fence(_sub(other, paid))
            for curve, slope in constraints:
                if slope < 0:
                    curve = tuple(c+slope*j for c, j in zip(curve, final_tick))
                self.fence(curve)
        except _Declined:
            self.last = last
            return None
        if self.peak is not None:
            self.peak(state, self.last, len(call.body))
        for v, dx in enumerate(motion):
            if dx:
                state[v] = tuple(c+dx*j for c, j in zip(state[v], paid))
        if self.peak is not None:
            self.peak(state, self.last, len(call.body))
        return paid

    def call(self, call):
        timer, guard, counter = call.timer, call.guard, call.counter
        quota, paid = self.values[timer], self.zero
        bridges = literal = 0
        while paid != quota:
            remaining = _sub(quota, paid)
            if not self.positive(remaining) or guard is not None and not self.positive(self.values[guard]):
                break
            if not call.body:
                paid = quota
                break
            if call.flat and bridges < 3 and (remaining[0] >= 4 or any(remaining[1:])):
                segment = self.tranche(call, remaining)
                if segment is not None:
                    paid = _add(paid, segment)
                    if paid == quota or not self.positive(_sub(quota, paid)):
                        break
                    if guard is not None and not self.positive(self.values[guard]):
                        break
                    # The symbolic pass at the interior policy change still
                    # runs the entire child and is charged once.
                    bridges += 1
            if literal == 16:
                raise _Declined
            self.run(call.body)
            paid = _offset(paid, 1)
            literal += 1
        self.values[timer] = _sub(self.values[timer], paid)
        if counter is not None:
            self.values[counter] = _add(self.values[counter], paid)
        return paid

    def run(self, body, payments=None, requests=None):
        self.budget.spend(len(body)*len(self.zero))
        peak = self.peak
        if peak is not None:
            peak(self.values, self.last)
        for operation in body:
            if type(operation) is tuple:
                self.row(operation)
            else:
                if requests is not None:
                    quota = self.values[operation.timer]
                paid = self.call(operation)
                if payments is not None:
                    payments.append(_trim(paid))
                if requests is not None:
                    requests.append((quota, bool(paid[0])))
            if peak is not None:
                peak(self.values, self.last)


@dataclass(frozen=True, slots=True)
class _Proof:
    length: int
    curves: tuple
    payments: tuple


def prove(body, state, horizon, budget, *, reads=None, minimum=3, maximum=6):
    """Prove a prefix on the original ordered rows. Samples only propose it."""
    if not body or horizon < 8:
        return None
    largest = max((v.bit_length() for v in state), default=0)
    if largest+(maximum+1)*horizon.bit_length() > budget.proof_bits:
        return None
    differences = [tuple(state)]
    previous = differences[:]
    exact = state
    zero = (0,)*len(state)
    live = frozenset(reads) if reads is not None else None
    try:
        for degree in range(1, min(maximum, horizon-1)+1):
            exact = tuple(exact_sample(body, exact, zero))
            current = [exact]
            for old in previous:
                current.append(_sub(current[-1], old))
            differences.append(current[-1])
            previous = current
            if degree < minimum:
                continue
            if degree > minimum and not (any(current[-1]) if live is None else
                                         any(current[-1][v] for v in live)):
                continue
            if live is None:
                curves = list(zip(*differences))
            else:
                curves = [c if v in live else (c[0],)+(0,)*degree
                          for v, c in enumerate(zip(*differences))]
            replay = _NewtonReplay(curves, horizon-1, budget)
            payments = [] if live is not None else None
            try:
                replay.run(body, payments)
            except _Declined:
                continue
            length = replay.last+1
            if length < max(8, degree+1):
                continue
            if any(_shift(c) != replay.values[v] for v, c in enumerate(curves) if live is None or v in live):
                continue
            if live is not None:
                # A write-only lane is an accumulator of the increments of
                # one pass. Its value was omitted from the recurrence.
                curves = [c if v in live else (c[0], *_offset(replay.values[v], -c[0]))
                          for v, c in enumerate(curves)]
            return _Proof(length, tuple(map(_trim, curves)), tuple(payments or ()))
    except (_Declined, _Exhausted):
        pass
    return None


def feedback_newton(word, group, values, horizon, stop, dates, exact_pass):
    if horizon < 64:
        return None
    body = _body(word, group)
    if body is None:
        return None
    state, elapsed = list(values), 0
    budget = proof_budget()
    for _ in range(4):
        remaining = horizon-elapsed
        proof = prove(body, state, remaining, budget, minimum=1 if elapsed else 3)
        if proof is None:
            break
        length = proof.length
        try:
            hit = first_zero(proof.curves[stop], length, budget) if stop is not None else None
        except _Exhausted:
            break
        if hit is not None or length == remaining:
            elapsed += hit if hit is not None else length
            if not dates:
                values[:] = state_at(proof.curves, hit if hit is not None else length)
            return elapsed, hit is not None, False
        state = state_at(proof.curves, length)
        elapsed += length
        exact_pass(state)
        elapsed += 1
        found = stop is not None and not state[stop]
        if found or elapsed == horizon:
            if not dates:
                values[:] = state
            return elapsed, found, False
    if elapsed:
        values[:] = state
        return FeedbackPrefix(elapsed)
    return None
