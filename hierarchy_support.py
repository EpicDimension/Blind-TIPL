"""Exact STOP on a bounded orbit of hierarchical D0 supports."""


_SETS = 64
_EDGES = 16
_MIN_CACHED_WORK = 6
_BOUNDARIES = 128
_WORK = 8192


def _bits(coordinates):
    return sum(1 << v for v in coordinates)


def _compile(events):
    body, parents = [], []
    for tag, row in events:
        if tag == 2:
            parent, header = parents.pop()
            parent.append((*header, tuple(body)))
            body = parent
        else:
            source, guards, targets = row
            operation = (1 << source[0], _bits(guards), _bits(targets))
            if tag == 1:
                parents.append((body, operation))
                body = []
            else:
                body.append(operation)
    return tuple(body)


def _step(body, mask, work):
    for op in body:
        work[0] -= 1
        if work[0] < 0:
            return None
        source, guards, targets = op[:3]
        need = source | guards
        if mask & need != need:
            continue
        if len(op) == 4:
            child = op[3]
            reached = _step(child, mask, work)
            # A partial payment may leave the timer positive. The support
            # alone does not distinguish that from an exact payment.
            if reached is None or reached & guards != guards:
                return None
            if reached != mask and _step(child, reached, work) != reached:
                return None
            # The timer and counter are reserved throughout the child.
            mask = reached
        mask = (mask & ~source) | targets
    return mask


def _remember(pool, tables, word, code, edges, learned):
    journal = pool._journal
    if journal is not None:
        from d0_journal import runtime_bytes

    if tables is None:
        tables = pool._hierarchy_support_plans = {}
        if journal is not None:
            journal.retained += tables.__sizeof__()
    if edges is None:
        if word not in tables:
            before = tables.__sizeof__()
            record = tables[word] = code, learned
            if journal is not None:
                journal.retained += tables.__sizeof__()-before+runtime_bytes(record)
        elif learned:
            tables[word] = code, learned
            if journal is not None:
                journal.retained += runtime_bytes(learned)
    elif learned:
        if journal is not None:
            before = runtime_bytes(edges)
        edges.update(learned)
        if journal is not None:
            journal.retained += runtime_bytes(edges)-before


def first_zero(word, values, stop, horizon=None):
    """Find an exact date or prove NEVER (-1). None leaves the old solver in charge."""
    if word.deltas or word.width > 64 or word.depth > 8 or len(word.program) > 128:
        return None
    if horizon is not None and (horizon < 2 or horizon < 8 and not any(
            values[word.program[start][1][0][0]] > 256 for start, _ in word.call_spans)):
        return None

    pool = word.pool
    tables = getattr(pool, '_hierarchy_support_plans', None)
    entry = tables.get(word) if tables is not None else None
    cold = entry is None
    if cold:
        code, edges = _compile(word.program), None
    else:
        code, edges = entry
    mask = _bits(i for i, value in enumerate(values) if value)
    bit = 1 << stop
    seen, work = {mask}, [_WORK]
    learned = None
    free = _EDGES-(0 if edges is None else len(edges))
    if cold and tables is not None and len(tables) >= _SETS:
        free = 0
    bound = _BOUNDARIES if horizon is None else min(_BOUNDARIES, horizon)
    for elapsed in range(1, bound+1):
        edge = None if edges is None else edges.get(mask)
        if edge is not None:
            mask, cost = edge
            work[0] -= cost
            if work[0] < 0:
                return None
        else:
            before = work[0]
            following = _step(code, mask, work)
            if following is None:
                return None
            cost = before-work[0]
            if free and (elapsed > 1 or edges is not None or cost >= _MIN_CACHED_WORK
                         or following & bit and following != mask):
                if learned is None:
                    learned = {}
                learned[mask] = following, cost
                free -= 1
            mask = following
        if not mask & bit:
            answer = elapsed
        elif mask in seen:
            answer = -1
        else:
            seen.add(mask)
            continue
        # Publish only after a proof, and avoid retaining a single cheap pass.
        if learned or cold and (tables is None or len(tables) < _SETS):
            _remember(pool, tables, word, code, edges, learned)
        return answer
    return None
