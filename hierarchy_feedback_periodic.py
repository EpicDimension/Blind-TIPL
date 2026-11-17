"""Bounded quadratic certificates for successive parent-pass phases."""

from d0_small_power import NumericLimitExceeded, _AGGREGATE_BITS, _INTEGER_BITS, check_state_bits
from hierarchy_feedback_newton import (
    _NewtonReplay, _shift, exact_sample, proof_budget, state_at,
)
from hierarchy_feedback_ray import FeedbackPrefix, _Declined, _body
from l0_dynamic import _Exhausted
from l0_linear import _polynomial_first


def _curve(a, b, c):
    return tuple((x, y-x, z-2*y+x) for x, y, z in zip(a, b, c))


def _peak_guard(bits, aggregate):
    def check(curves, last, rows=0):
        index_bits = last.bit_length()
        upper, total = 0, 0
        for a, b, c in curves:
            sizes = (a.bit_length(), b.bit_length()+index_bits if b and last else 0,
                     c.bit_length()+2*index_bits if c and last >= 2 else 0)
            count = sum(bool(size) for size in sizes)
            bound = max(sizes)+(count-1).bit_length() if count else 1
            upper = max(upper, bound)
            total += bound
        if rows:
            # Every child boundary in a translation lies between its endpoints
            # coordinatewise. Each ordinary row can at most double that mass.
            upper += (len(curves)-1).bit_length()+rows
            total = upper*len(curves)
        if upper > bits or total > aggregate:
            raise _Declined

    return check


def prove_periodic(body, state, horizon, *, peak=None, requests=None):
    """Return the proved number of passes and a quadratic for each boundary."""
    if not body or not 0 < len(state) <= 64 or horizon < 64:
        return None
    budget = proof_budget()
    if max(state).bit_length()+3*horizon.bit_length() > budget.proof_bits:
        return None
    samples = [state]
    zero = (0,)*len(state)
    try:
        for period in range(2, 9):
            while len(samples) <= 3*period:
                budget.spend(len(body)*len(zero))
                samples.append(check_state_bits(exact_sample(body, samples[-1], zero)))
            anchor = _curve(samples[0], samples[period], samples[2*period])
            if state_at(anchor, 3) != list(samples[3*period]):
                continue
            phases = (anchor, *(_curve(samples[j], samples[period+j], samples[2*period+j])
                                for j in range(1, period)))
            if not any(c[2] for phase in phases for c in phase):
                continue
            shifted = tuple(map(_shift, anchor))
            length = horizon
            phases_requests = [] if requests is not None else None
            for j, (phase, target) in enumerate(zip(phases, (*phases[1:], shifted))):
                replay = _NewtonReplay(phase, (length-1-j)//period, budget, peak)
                paid = [] if phases_requests is not None else None
                try:
                    replay.run(body, requests=paid)
                except _Declined:
                    break
                if tuple(replay.values) != target:
                    break
                length = min(length, j+period*(replay.last+1))
                if length < 4*period:
                    break
                if phases_requests is not None:
                    phases_requests.append(paid)
            else:
                if requests is not None:
                    requests.extend(phases_requests)
                return length, phases
    except (_Declined, _Exhausted, NumericLimitExceeded):
        pass
    return None


def _stop(length, phases, stop):
    period = len(phases)
    first = None
    # At the end of phase p-1, the first reachable coordinate is cycle 1.
    for j in range(1, period+1):
        curve = phases[j % period][stop]
        if j == period:
            curve = _shift(curve)
        k = _polynomial_first(*curve, 'STOP')
        if k is not None and (step := j+period*k) <= length:
            first = step
            length = step-1
    return first


def _learn_calls(word, pending, requests, length, period, scope):
    for phase, payments in enumerate(requests[:length]):
        last = (length-1-phase)//period
        for at, call in pending:
            quota, active = payments[at]
            if not active or call.flat.prepared is not None:
                continue
            a, b, c = quota
            # An active quadratic timer can equal one at all of its first
            # three sampled boundaries only when it stays one.
            if a > 1 or last and (a+b > 1 or last >= 2 and a+2*b+c > 1):
                linked = None if scope is None else (scope[0], call.ordinal, scope[1])
                call.flat.prepare(word, linked)


def feedback_periodic(word, group, values, horizon, stop, dates, scope=None):
    if horizon < 4096 or word.width > 64 or any(call.flat is None for _, call, _ in group.activation):
        return None
    body = _body(word, group)
    pending = tuple((at, call) for at, (_, call, _) in enumerate(group.activation)
                    if len(call.flat.rows) > 1 and call.flat.prepared is None)
    requests = [] if pending else None
    bits = _INTEGER_BITS.get()
    peak = _peak_guard(bits, _AGGREGATE_BITS.get()) if bits else None
    proof = prove_periodic(body, values, horizon, peak=peak, requests=requests)
    if proof is None:
        return None
    length, phases = proof
    hit = _stop(length, phases, stop) if stop is not None else None
    found = hit is not None
    length = hit if found else length
    if pending:
        _learn_calls(word, pending, requests, length, len(phases), scope)
    complete = found or length == horizon
    if not dates or not complete:
        rounds, phase = divmod(length, len(phases))
        values[:] = state_at(phases[phase], rounds)
    return (length, found, False) if complete else FeedbackPrefix(length)
