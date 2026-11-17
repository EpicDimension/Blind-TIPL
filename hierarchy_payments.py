"""Compose small D0 groups on a verified calendar of child payments."""

from dataclasses import dataclass

from d0_small_power import _AGGREGATE_BITS, _INTEGER_BITS


_WIDTH = 16
_ROWS = 96
_ROOT_PHASES = 32
_CHILD_PHASES = 64
_WORK = 8192
_CLOCK_BITS = 256
_MATRIX_BITS = 4096
_CACHED_BYTES = 64 << 10
_CACHED_GROUPS = 16


class _Decline(Exception):
    pass


@dataclass(frozen=True, slots=True)
class _Call:
    timer: int
    guard: int
    counter: int | None
    body: tuple


@dataclass(frozen=True, slots=True)
class _Shape:
    mapping: tuple
    control: tuple
    slots: tuple
    code: tuple


def _shape(group):
    operations = group.operations
    rows, calls = [], []
    for op in operations:
        if hasattr(op, 'rows'):
            block = op.rows
        else:
            calls.append(op)
            block = op.flat.rows
        if len(rows)+len(block) > _ROWS or any(len(sources) != 1 for sources, _, _ in block):
            return None
        rows.extend(block)
    control = {call.timer for call in calls}
    touched = {v for s, g, t in rows for v in s+g+t} | control
    touched.update(v for op in calls for v in (op.guard, op.counter) if v is not None)
    if len(touched) > _WIDTH:
        return None
    while True:
        ancestors = control | {src for (src,), _, targets in rows if control.intersection(targets)}
        if len(ancestors) == len(control):
            break
        control = ancestors

    mapping = tuple(sorted(touched))
    local = {v: i for i, v in enumerate(mapping)}
    active = tuple(local[v] for v in sorted(control))
    indices = {v: i for i, v in enumerate(active)}
    slots = tuple(indices.get(v) for v in range(len(mapping)))

    def prepare(rows):
        result = []
        for (source,), guards, targets in rows:
            source = local[source]
            targets = tuple(map(local.__getitem__, targets))
            need = (1 << source) | sum(1 << local[v] for v in guards)
            result.append((source, need, sum(1 << v for v in targets), targets,
                           slots[source], tuple(slots[v] for v in targets if slots[v] is not None)))
        return tuple(result)

    return _Shape(mapping, active, slots, tuple(
        prepare(op.rows) if hasattr(op, 'rows') else
        _Call(local[op.timer], 0 if op.guard is None else 1 << local[op.guard],
              local.get(op.counter), prepare(op.flat.rows)) for op in operations))


def _ordinary(code, mask, control, work):
    work[0] -= len(code)
    if work[0] < 0:
        raise _Decline
    for source, need, output, _, slot, targets in code:
        if mask & need != need:
            continue
        mask = (mask & ~(1 << source)) | output
        if slot is not None:
            amount = control[slot]
            control[slot] = 0
            for target in targets:
                control[target] += amount
                if control[target].bit_length() > _CLOCK_BITS:
                    raise _Decline
    return mask


@dataclass(frozen=True, slots=True)
class _Payment:
    masks: tuple
    repeat: int
    paid: int
    residual: int


def _child(call, mask, control, available, work):
    seen, states = {}, []
    for paid in range(min(available, _CHILD_PHASES+1)):
        key = mask, tuple(control)
        repeat = seen.get(key)
        if repeat is not None:
            mask, end = states[repeat+(available-repeat) % (paid-repeat)]
            control[:] = end
            return mask, _Payment(tuple(m for m, _ in states), repeat, available, 0)
        if paid == _CHILD_PHASES:
            raise _Decline
        seen[key] = paid
        states.append(key)
        mask = _ordinary(call.body, mask, control, work)
        if call.guard and not mask & call.guard:
            paid += 1
            return mask, _Payment(tuple(m for m, _ in states), paid, paid, available-paid)
    return mask, _Payment(tuple(m for m, _ in states), available, available, 0)


@dataclass(frozen=True, slots=True)
class _Calendar:
    key: tuple
    masks: tuple
    phases: tuple
    repeat: int


def _schedule(shape, key, stop):
    mask, exact = key
    if any(value.bit_length() > _CLOCK_BITS for value in exact):
        raise _Decline
    seen, masks, phases = {}, [], []
    work = [_WORK]
    control = list(exact)
    expanded = 0
    for elapsed in range(_ROOT_PHASES+1):
        if stop and not mask & stop:
            if expanded <= 256:
                raise _Decline
            return _Calendar(key, (*masks, mask), tuple(phases), len(phases))
        state = mask, tuple(control)
        if state in seen:
            if expanded <= 256:
                raise _Decline
            return _Calendar(key, tuple(masks), tuple(phases), seen[state])
        if elapsed == _ROOT_PHASES:
            break
        seen[state] = elapsed
        masks.append(mask)
        cuts = []
        for operation in shape.code:
            if isinstance(operation, tuple):
                mask = _ordinary(operation, mask, control, work)
                continue
            slot = shape.slots[operation.timer]
            available = control[slot]
            payment = None
            if available and (not operation.guard or mask & operation.guard):
                mask, payment = _child(operation, mask, control, available, work)
                expanded += payment.paid*len(operation.body)
                control[slot] = payment.residual
                if not payment.residual:
                    mask &= ~(1 << operation.timer)
                if operation.counter is not None:
                    mask |= 1 << operation.counter
                    counter = shape.slots[operation.counter]
                    if counter is not None:
                        control[counter] += payment.paid
                        if control[counter].bit_length() > _CLOCK_BITS:
                            raise _Decline
            cuts.append(payment)
        phases.append(tuple(cuts))
    raise _Decline


def _identity(mask, width):
    diag = tuple(int(bool(mask >> v & 1)) for v in range(width))
    return tuple(tuple(x if j == i else 0 for j in range(width)) for i, x in enumerate(diag)), diag


def _sparse(rows):
    return tuple(tuple((i, x) for i, x in enumerate(row) if x) for row in rows)


def _mass(rows):
    return tuple(map(sum, zip(*rows, strict=True)))


def _compose(left, right):
    before, before_peak = left
    after, after_peak = right
    width = len(before)
    zero = (0,)*width

    def combine(terms):
        if not terms:
            return zero
        index, coefficient = terms[0]
        row = before[index]
        if coefficient != 1:
            row = tuple(coefficient*x for x in row)
        for index, coefficient in terms[1:]:
            row = tuple(x+coefficient*y for x, y in zip(row, before[index]))
        return row

    # Rows are nonnegative. The maximum mass in a concatenation includes
    # every original boundary, even where a later row erases an output.
    rows = tuple(map(combine, _sparse(after)))
    peak = tuple(map(max, zip(before_peak, combine(tuple((i, x) for i, x in enumerate(after_peak) if x)))))
    if max(peak).bit_length() > _MATRIX_BITS:
        raise _Decline
    return rows, peak


def _power(result, factor, steps):
    while steps:
        if steps & 1:
            result = _compose(result, factor)
        steps >>= 1
        if steps:
            factor = _compose(factor, factor)
    return result


def _plain(code, mask, matrix):
    width = len(matrix[0])
    rows, peak = matrix
    rows, empty = list(rows), (0,)*width
    for source, need, targets_mask, targets, _, _ in code:
        if mask & need != need:
            continue
        mask = (mask & ~(1 << source)) | targets_mask
        amount, rows[source] = rows[source], empty
        for target in targets:
            rows[target] = tuple(a+b for a, b in zip(rows[target], amount))
        if len(targets) > 1:
            peak = tuple(map(max, zip(peak, _mass(rows))))
    if max(peak).bit_length() > _MATRIX_BITS:
        raise _Decline
    return mask, (tuple(rows), peak)


def _phase(shape, calendar, index):
    width = len(shape.mapping)+1
    unit = 1 << (width-1)
    mask = calendar.masks[index]
    matrix = _identity(mask | unit, width)
    payments = iter(calendar.phases[index])
    for operation in shape.code:
        if isinstance(operation, tuple):
            mask, matrix = _plain(operation, mask, matrix)
            continue
        payment = next(payments)
        if payment is None:
            continue
        repeat, masks = payment.repeat, payment.masks
        for start in masks[:repeat]:
            mask, matrix = _plain(operation.body, start, matrix)
        if repeat != len(masks):
            laps, partial = divmod(payment.paid-repeat, len(masks)-repeat)
            identity = cycle = _identity(masks[repeat] | unit, width)
            for start in masks[repeat:]:
                mask, cycle = _plain(operation.body, start, cycle)
            if identity != cycle:
                matrix = _power(matrix, cycle, laps)
            for start in masks[repeat:repeat+partial]:
                mask, matrix = _plain(operation.body, start, matrix)
        rows, peak = matrix
        rows = list(rows)
        rows[operation.timer] = (0,)*(width-1)+(payment.residual,)
        if payment.residual:
            mask |= 1 << operation.timer
        else:
            mask &= ~(1 << operation.timer)
        if operation.counter is not None:
            counter = rows[operation.counter]
            rows[operation.counter] = counter[:-1]+(counter[-1]+payment.paid,)
            mask |= 1 << operation.counter
        peak = tuple(map(max, zip(peak, _mass(rows))))
        matrix = tuple(rows), peak
    return matrix


def _operator(shape, calendar, elapsed):
    width = len(shape.mapping)+1
    unit = 1 << (width-1)
    repeat, end = calendar.repeat, len(calendar.phases)
    result = _identity(calendar.masks[0] | unit, width)
    for i in range(min(repeat, elapsed)):
        result = _compose(result, _phase(shape, calendar, i))
    if elapsed > repeat:
        laps, partial = divmod(elapsed-repeat, end-repeat)
        phases = tuple(_phase(shape, calendar, i)
                       for i in range(repeat, end if laps else repeat+partial))
        if laps:
            identity = cycle = _identity(calendar.masks[repeat] | unit, width)
            for phase in phases:
                cycle = _compose(cycle, phase)
            if identity != cycle:
                result = _power(result, cycle, laps)
        for phase in phases[:partial]:
            result = _compose(result, phase)
    return _sparse(result[0][:-1]), result[1]


def _store(pool, key, cache, group, shape, calendar, operator, previous):
    if cache is not None and key not in cache and len(cache) >= _CACHED_GROUPS:
        return
    from d0_journal import runtime_bytes

    candidates = ((calendar, operator),)
    if previous is not None:
        alternate = next((pair for pair in previous[2] if pair[0].key != calendar.key), None)
        if alternate is not None:
            candidates += (alternate,)
    key_size = runtime_bytes(key, (key[0],))
    size = runtime_bytes((shape, candidates))+key_size
    if size > _CACHED_BYTES and len(candidates) > 1:
        candidates = candidates[:1]
        size = runtime_bytes((shape, candidates))+key_size
    if size > _CACHED_BYTES and len(operator) > 1:
        candidates = ((calendar, operator[:1]),)
        size = runtime_bytes((shape, candidates))+key_size
    if size > _CACHED_BYTES:
        return
    if cache is None:
        cache = pool._hierarchy_payment_plans = {}
    before = cache.__sizeof__()
    # The identity key must stay valid if the original tape is rebuilt.
    cache[key] = group, shape, candidates, size
    if (journal := pool._journal) is not None:
        journal.retained += cache.__sizeof__()-before+size-(0 if previous is None else previous[-1])


def _promote(cache, key, record, pair, operator=None):
    group, shape, candidates, size = record
    operators = pair[1]
    entry = pair if operator is None or operator is operators[0] else (pair[0], (operator, operators[0]))
    others = candidates[1:] if pair is candidates[0] else candidates[:1]
    cache[key] = group, shape, (entry, *others), size


def run(word, group, values, steps, stop, dates, scope, *, hot_only=False):
    if steps < 64 or steps.bit_length() > _CLOCK_BITS or word.deltas:
        return None
    pool = word.pool
    cache = getattr(pool, '_hierarchy_payment_plans', None)
    if hot_only and cache is None:
        return None
    key = word, id(group)
    record = cache.get(key) if cache is not None else None
    if record is None:
        if hot_only or len(group.activation) > 8 or any(
                call.flat is None or len(call.flat.rows) > _ROWS for _, call, _ in group.activation):
            return None
        if not any(values[call.timer]*len(call.flat.rows) > 256 for _, call, _ in group.activation):
            return None
        shape = _shape(group)
        if shape is None:
            return None
        candidates = ()
    else:
        _, shape, candidates, _ = record
    state = tuple(map(values.__getitem__, shape.mapping))
    mask = sum(1 << v for v, x in enumerate(state) if x)
    start = mask, tuple(state[v] for v in shape.control)
    stop_bit = 0 if stop is None or stop not in shape.mapping else 1 << shape.mapping.index(stop)
    if stop_bit and not mask & stop_bit:
        return 0, True, False
    pair = next((p for p in candidates if p[0].key == start), None)
    new_calendar = pair is None
    if hot_only and new_calendar:
        return None
    try:
        if new_calendar:
            calendar, operators = _schedule(shape, start, stop_bit), ()
        else:
            calendar, operators = pair
        first = (next((at for at, support in enumerate(calendar.masks)
                       if not support & stop_bit), None) if stop_bit else None)
        found = first is not None and first <= steps
        elapsed = first if found else steps
        never = stop is not None and first is None
        if dates:
            if new_calendar and calendar.repeat < len(calendar.phases):
                _store(pool, key, cache, group, shape, calendar, (), record)
            elif pair is not None and pair is not candidates[0]:
                _promote(cache, key, record, pair)
            return elapsed, found, never
        if hot_only and steps < 1 << 16 and found and elapsed < 64:
            return None
        state = (*state, 1)
        cached = next((op for op in operators if op[0] == elapsed), None)
        if cached is None:
            sparse, peak = _operator(shape, calendar, elapsed)
        else:
            _, sparse, peak = cached
        if bits := _INTEGER_BITS.get():
            upper = sum(x*y for x, y in zip(peak, state)).bit_length() or 1
            if upper > bits or len(values)*upper > _AGGREGATE_BITS.get():
                return None
        output = tuple(sum(x*state[v] for v, x in row) for row in sparse)
        if cached is None:
            for index, (_, call, _) in enumerate(group.activation):
                if call.flat.prepared is None and any(
                        phase[index] is not None and phase[index].paid > 1
                        for phase in calendar.phases[:elapsed]):
                    linked = None if scope is None else (scope[0], call.ordinal, scope[1])
                    call.flat.prepare(word, linked)
        for v, value in zip(shape.mapping, output):
            values[v] = value
        if cached is None and calendar.repeat < len(calendar.phases):
            _store(pool, key, cache, group, shape, calendar,
                   ((elapsed, sparse, peak), *operators[:1]), record)
        elif cached is not None and (pair is not candidates[0] or cached is not operators[0]):
            _promote(cache, key, record, pair, cached)
        return elapsed, found, never
    except _Decline:
        return None
