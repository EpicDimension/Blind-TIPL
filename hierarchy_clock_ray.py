"""Certify an affine interval of a flat controller with deltas."""

from l0_generic import one_pass


def affine_run(rows, values, horizon):
    if horizon < 2:
        return None
    end = list(values)
    one_pass(rows, end)
    slope = tuple(b-a for a, b in zip(values, end))
    offsets, rates = list(values), list(slope)
    last = horizon-1
    # Replay each row on x+k*slope. Bound the last input pass that
    # still makes the same choices at every original instruction cut.
    for sources, guards, targets in rows:
        for g in guards:
            if not offsets[g]:
                if rates[g]:
                    return None
                break
            if rates[g] < 0:
                last = min(last, (offsets[g]-1)//-rates[g])
        else:
            a = sources[0]
            if len(sources) == 2:
                b = sources[1]
                if offsets[b] < offsets[a] or offsets[b] == offsets[a] and rates[b] < rates[a]:
                    a, b = b, a
                if rates[a] > rates[b]:
                    last = min(last, (offsets[b]-offsets[a])//(rates[a]-rates[b]))
            amount, rate = offsets[a], rates[a]
            for v in sources:
                offsets[v] -= amount
                rates[v] -= rate
            for v in targets:
                offsets[v] += amount
                rates[v] += rate
        if not last:
            return None
    # The replay's intercept is x+slope. Its unchanged slope closes
    # the induction up to the first guard or minimum that can change.
    return (last+1, slope) if tuple(rates) == slope else None


def quadratic_clock(rows, entry, paid):
    """Prove a D0 payment sequence with constant second difference."""
    if len(entry) > 32 or len(rows) > 64 or any(len(s) != 1 for s, _, _ in rows):
        return None
    once = list(entry)
    one_pass(rows, once)
    twice = once.copy()
    one_pass(rows, twice)
    first = [b-a for a, b in zip(entry, once)]
    second = [c-b-d for b, c, d in zip(once, twice, first)]
    if first[paid] < 0 or second[paid] < 0:
        return None
    # Every guard keeps its sign at its original cut on the proposed
    # trajectory x+k*d+choose(k,2)*e. Verify the shifted coefficients.
    values, slopes, curves = list(entry), first.copy(), second.copy()
    for (source,), guards, targets in rows:
        for g in guards:
            if not values[g]:
                if slopes[g] or curves[g]:
                    return None
                break
            if slopes[g] < 0 or curves[g] < 0:
                return None
        else:
            for lane in (values, slopes, curves):
                amount = lane[source]
                lane[source] = 0
                for v in targets:
                    lane[v] += amount
    if values == once and curves == second and all(y == d+e for y, d, e in zip(slopes, first, second)):
        return first[paid], second[paid]
