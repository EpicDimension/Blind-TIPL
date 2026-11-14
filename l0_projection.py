"""Backward dependencies for original L0 observations."""

from operator import itemgetter


def mask_code(rows):
    code, consumed = [], 0
    for (source,), guards, targets in rows:
        source = 1 << source
        consumed |= source
        code.append((source | sum(1 << v for v in guards), source,
                     sum(1 << v for v in targets)))
    return consumed, tuple(code)


def _before(required, source, targets, live):
    if required == source:
        return live | source if live & targets else live & ~source
    return live | required if live & (source | targets) else live


def mask_inputs(code, live):
    for required, source, targets in reversed(code):
        live = _before(required, source, targets, live)
    return live


def closed_mask(code, live):
    while True:
        expanded = live | mask_inputs(code, live)
        if expanded == live:
            return live
        live = expanded


class Observation:
    """A small unary Boolean orbit observed at an original instruction cut."""
    __slots__ = ('live', 'bit', 'before', 'after', 'last')

    def __init__(self, code, cut, bit, live):
        before, after = [], []
        incoming = live
        for pc in range(len(code)-1, -1, -1):
            if pc+1 == cut:
                incoming |= bit
            required, source, targets = row = code[pc]
            if incoming & (source | targets):
                (before if pc < cut else after).append(row)
                incoming = _before(required, source, targets, incoming)
        self.before, self.after = tuple(reversed(before)), tuple(reversed(after))
        self.live, self.bit, self.last = live, bit, None

    def guide(self, initial):
        initial &= self.live
        if self.last is not None and self.last[0] == initial:
            return self.last[1]
        mask, bits, seen = initial, 0, {}
        before, after, live, bit = self.before, self.after, self.live, self.bit
        limit = min(1024, 8192//max(1, len(before)+len(after)))
        for step in range(limit+1):
            start = seen.get(mask)
            if start is not None:
                guide = start, step-start, bits & ((1 << start)-1), bits >> start
                self.last = initial, guide
                return guide
            if step == limit:
                break
            seen[mask] = step
            for required, source, targets in before:
                if mask & required == required:
                    mask = (mask ^ source) | targets
            bits |= bool(mask & bit) << step
            for required, source, targets in after:
                if mask & required == required:
                    mask = (mask ^ source) | targets
            mask &= live
        self.last = initial, None
        return None


def observation(code, cut, variable, width):
    bit = 1 << variable
    live = closed_mask(code, mask_inputs(code[:cut], bit))
    if live.bit_count()*4 <= width*3:
        return Observation(code, cut, bit, live)
    return None


def stop_slice(rows, width, stop):
    """Project a numeric word onto a closed set of boundary coordinates."""
    links = tuple((sum(1 << v for v in sources+targets),
                   sum(1 << v for v in sources+guards)) for sources, guards, targets in rows)
    live = 1 << stop
    while True:
        expanded = live
        for writes, reads in links:
            if expanded & writes:
                expanded |= reads
        if expanded == live:
            break
        if expanded.bit_count()*4 > width*3:
            return None
        live = expanded
    coordinates = tuple(v for v in range(width) if live & (1 << v))
    indices = {v: i for i, v in enumerate(coordinates)}
    program = tuple((tuple(indices[v] for v in sources), tuple(indices[v] for v in guards),
                     tuple(indices[v] for v in targets if v in indices))
                    for (sources, guards, targets), (writes, _) in zip(rows, links) if live & writes)
    return coordinates, program, indices[stop]


def bounded_date(word, values, steps, stop):
    """Prepare a smaller date evaluator only after a nontrivial first query."""
    original = word.generic()
    if stop not in original.consumed:
        return original.run_bounded(values, steps, stop)
    pool = word.pool
    cache = getattr(pool, '_l0_date_projections', None)
    key = word, stop
    candidate = None if cache is None else cache.get(key)
    if candidate is True:
        from l0_generic import GenericPlan
        from l0_words import Ledger

        projected = stop_slice(word.program, word.width, stop)
        candidate = False
        if projected is not None:
            coordinates, rows, variable = projected
            ledger = getattr(pool, '_l0_date_projection_ledger', None)
            if ledger is None:
                ledger = pool._l0_date_projection_ledger = Ledger(1024, 512 << 10)
            read = itemgetter(*coordinates)
            candidate = read, GenericPlan(rows, len(coordinates), ledger=ledger), variable
        cache[key] = candidate
    if candidate and candidate[0] is not None:
        read, plan, variable = candidate
        if steps <= max(64, 16384//len(plan.program)):
            compact = read(values)
            if plan.width == 1:
                compact = (compact,)
            result = plan.run_bounded(compact, steps, variable, _reuse_dynamic=True)
            if result.status != 'UP_TO':
                return result
            # Retain the stronger original route. A short inconclusive probe
            # doesn't invalidate the projection for later inputs or horizons.
            if result.stats.get('literal_passes', 0) >= 8:
                cache[key] = None, plan, variable  # Keep ledger charges backed by facts.
    result = original.run_bounded(values, steps, stop)
    if candidate is None and result.steps > 2 and (result.status != 'UP_TO' or
                                                  result.stats.get('literal_passes', 0) >= 8):
        if cache is None:
            cache = pool._l0_date_projections = {}
        if len(cache) < 128:
            cache[key] = True
    return result
