"""Certify the ordered tuple of payments at the calls of a flat controller."""

from hierarchy_clock_ray import affine_run
from l0_generic import one_pass


def quota_schedule(rows, entry, paid, horizon):
    width = len(entry)
    if width > 64 or len(rows) > 256 or not paid:
        return None
    consumed = {v for sources, _, _ in rows for v in sources}
    guards = {v for _, conditions, _ in rows for v in conditions} - consumed
    dead = tuple(v for v in range(width) if v not in consumed and v not in guards)
    state = list(entry)

    def compact():
        for v in guards:
            state[v] = int(bool(state[v]))
        for v in dead:
            state[v] = 0

    compact()
    checkpoint = tuple(state)
    prefix, power = 0, 1
    ticks = []
    budget = min(256, 16384//max(1, len(rows)+width))
    for at in range(min(horizon, budget)):
        if any(state[v].bit_length() > 1024 for v in consumed):
            return None
        if at in (4, 16) and horizon-at >= 64:
            # A signed affine proof can certify a constant quota through
            # this horizon even while a numeric reserve is changing.
            ray = affine_run(rows, state, horizon-at)
            if ray is not None and ray[0] == horizon-at:
                return tuple(ticks), (tuple(ray[1][v] for v in paid),)
        one_pass(rows, state)
        ticks.append(tuple(state[v] for v in paid))
        compact()
        current = tuple(state)
        if current == checkpoint:
            return tuple(ticks[:prefix]), tuple(ticks[prefix:])
        if at+1-prefix == power:
            checkpoint, prefix, power = current, at+1, 2*power
    return (tuple(ticks), ()) if horizon == len(ticks) else None
