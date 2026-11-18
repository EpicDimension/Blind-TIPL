"""Finitely supplied deltas over the existing ordinary D0 evaluator.

Only first-delta observations and safe ordinary operators are mask keyed.
The result of a delta pass always belongs to the numeric query.
"""
from d0 import _natural, _vector
from d0_journal import runtime_bytes
from nonrenewable import (EventPlan, _Pieces, _advance, _intersection,
                         _mask, _next_positive, validate_background)


_UNIFORM_LADDER_BYTES = 32 << 10


def closure(program):
    """Least producer-closed set, requiring every source of each row."""
    producers, consumers = {}, {}
    for pc, (sources, _, targets) in enumerate(program):
        for source in sources:
            consumers.setdefault(source, []).append(pc)
        for target in targets:
            producers[target] = producers.get(target, 0)+1
    missing = [len(row[0]) for row in program]
    queue = [v for v in consumers if not producers.get(v, 0)]
    selected = bytearray(len(program))
    for variable in queue:
        for pc in consumers[variable]:
            missing[pc] -= 1
            if missing[pc]:
                continue
            selected[pc] = 1
            for target in program[pc][2]:
                producers[target] -= 1
                if not producers[target] and target in consumers:
                    queue.append(target)
    return tuple(pc for pc, yes in enumerate(selected) if yes)


def numeric_variables(program):
    """Quantitative predecessors of all delta sources; guards need only bits."""
    producers = {}
    for sources, _, targets in program:
        for target in targets:
            producers.setdefault(target, []).append(sources)
    variables = {v for sources, _, _ in program if len(sources) == 2 for v in sources}
    queue = list(variables)
    for variable in queue:
        for sources in producers.get(variable, ()):
            for source in sources:
                if source not in variables:
                    variables.add(source)
                    queue.append(source)
    return tuple(sorted(variables))


class SparseOperator:
    """Canonical changed rows; all omitted rows are identity."""
    __slots__ = ('width', 'rows', '_zeros', '_copies', '_sums')

    def __init__(self, width, rows):
        self.width, self.rows = width, rows
        zeros = tuple(i for i, row in rows if not row)
        self._zeros = bytes(zeros) if width <= 256 and len(zeros) >= 8 else zeros
        self._copies = tuple((i, row[0][0]) for i, row in rows if len(row) == 1 and row[0][1] == 1)
        self._sums = tuple(entry for entry in rows if entry[1] and
                           (len(entry[1]) != 1 or entry[1][0][1] != 1))

    def apply(self, values):
        if not self.rows:
            return values
        output = list(values)
        for i in self._zeros:
            output[i] = 0
        for i, j in self._copies:
            output[i] = values[j]
        for i, row in self._sums:
            total = 0
            for j, coefficient in row:
                value = values[j]
                total += value if coefficient == 1 else coefficient*value
            output[i] = total
        return tuple(output)


def get_operator(pool, width, rows):
    """Validate/intern the portable sparse operator, including unused objects."""
    if type(width) is not int or width <= 0 or not isinstance(rows, tuple):
        raise ValueError('invalid finite-delta operator')
    previous = -1
    for entry in rows:
        if (not isinstance(entry, tuple) or len(entry) != 2 or
                type(entry[0]) is not int or not previous < entry[0] < width or
                not isinstance(entry[1], tuple)):
            raise ValueError('invalid finite-delta changed row')
        i, row = entry
        previous, column = i, -1
        for term in row:
            if (not isinstance(term, tuple) or len(term) != 2 or
                    type(term[0]) is not int or not column < term[0] < width or
                    type(term[1]) is not int or term[1] <= 0):
                raise ValueError('invalid finite-delta coefficient')
            column = term[0]
        if row == ((i, 1),):
            raise ValueError('identity rows must be implicit')
    key = width, rows
    known = pool._finite_delta_ops.get(key)
    if known is None:
        known = pool._finite_delta_ops[key] = SparseOperator(width, rows)
        if (journal := pool._journal) is not None:
            journal.add(12, known, 40+sum(40+len(row)*56 for row in rows))
    return known


def _compose(changed, later):
    """Replace changed by later @ changed without a square matrix."""
    updates = {}
    for i, terms in later:
        row = {}
        for j, coefficient in terms:
            previous = changed.get(j)
            if previous is None:
                row[j] = row.get(j, 0)+coefficient
            else:
                for column, value in previous:
                    row[column] = row.get(column, 0)+coefficient*value
        updates[i] = tuple(sorted(row.items()))
    for i, row in updates.items():
        if row == ((i, 1),):
            changed.pop(i, None)
        else:
            changed[i] = row


def _ordinary_rows(program, coordinates):
    """Changed rows of one unguarded pass, in a producer-closed projection."""
    changed = {}
    for (source,), _, targets in program:
        if source not in coordinates:
            continue
        source = coordinates[source]
        amount = changed.get(source, ((source, 1),))
        changed[source] = ()
        if amount:
            for target in targets:
                if target in coordinates:
                    i = coordinates[target]
                    row = dict(changed.get(i, ((i, 1),)))
                    for j, coefficient in amount:
                        row[j] = row.get(j, 0)+coefficient
                    changed[i] = tuple(sorted(row.items()))
    return changed


def _shift(guide, lower):
    if not isinstance(guide, _Pieces):
        return _advance(guide, lower)
    phases = []
    for start, length, part in guide.phases:
        if length is not None and start+length <= lower:
            continue
        begin = max(start, lower)
        phases.append((begin-lower, None if length is None else start+length-begin,
                       _advance(part, begin-start)))
    return _Pieces(phases)


def _windows(guide):
    phases = guide.phases if isinstance(guide, _Pieces) else ((0, None, guide),)
    begin = end = None
    for start, length, part in phases:
        mu, period, prefix, cycle = part
        if mu or cycle not in (0, (1 << period)-1):
            raise AssertionError('finitely supplied source changes in stable background')
        if cycle:
            if begin is None:
                begin = start
            end = None if length is None else start+length
        elif begin is not None:
            yield begin, start
            begin = end = None
    if begin is not None:
        yield begin, end


def _source_windows(first, second):
    left, right = iter(_windows(first)), iter(_windows(second))
    a, b = next(left, None), next(right, None)
    while a is not None and b is not None:
        start = max(a[0], b[0])
        end = b[1] if a[1] is None else a[1] if b[1] is None else min(a[1], b[1])
        if end is None or start < end:
            yield start, end
        if end is None:
            return
        if a[1] == end:
            a = next(left, None)
        if b[1] == end:
            b = next(right, None)


class FiniteDeltaPlan(EventPlan):
    __slots__ = ('finite', 'resources', 'projections', 'endpoints', '_qindex',
                 '_boolean_parts', '_shadow_execution', '_ordinary_sources', '_uniform')
    _storage_kind, _hit_slot, _observation_slot = 11, 95, 97

    def __init__(self, word, background=None, mapping=None, finite=None):
        expected = word.finite_delta_pcs
        if (word.calls or not word.deltas or not expected or
                finite is not None and finite != expected):
            raise ValueError('expected finitely supplied flat delta component')
        self.finite = expected
        from components import _normalize, _split
        if mapping is None:
            events = tuple((0, row) for row in word.program if len(row[0]) == 1)
            local, mapping = _normalize(events)
            background = _split(word.pool, local, len(mapping)) if local else None
        else:
            if not isinstance(mapping, tuple) or any(type(v) is not int for v in mapping):
                raise ValueError('invalid finite-delta background map')
            validate_background(word, background, mapping)
        self.word, self.background, self.mapping = word, background, mapping
        self.hits, self.observations, self.projections = {}, {}, {}
        self._pass_readers = None if len(word.program) >= 64 else False
        self._guide_readers = None
        self.endpoints = {}
        self._shadow_execution = None
        self._uniform = None
        self.resources = numeric_variables(word.program)
        self._qindex = {v: i for i, v in enumerate(self.resources)}
        self._routes = {}
        if background is not None:
            for owner, part in enumerate(background.parts):
                for local in part.word.owned:
                    coordinate = part.local_to_global[local]
                    self._routes[mapping[coordinate]] = background._routes[coordinate]
        self._boolean_parts = (() if background is None else tuple(
            (part, tuple((i, mapping[part.local_to_global[i]]) for i in part.word.owned
                         if mapping[part.local_to_global[i]] not in self._qindex))
            for part in background.parts
            if any(mapping[part.local_to_global[i]] not in self._qindex for i in part.word.owned)))
        counts = [0]*len(background.parts) if background is not None else []
        self._counts, markers, consumed = {}, [], set()
        for pc, (sources, guards, _) in enumerate(word.program):
            consumed.update(sources)
            if len(sources) == 2:
                for variable in sources+guards:
                    route = self._routes.get(variable)
                    if route is not None:
                        self._counts[pc, route[0]] = counts[route[0]]
                markers.append((pc, sources, guards))
            else:
                counts[self._routes[sources[0]][0]] += 1
        self._markers = tuple(markers)
        self._consumed = sum(1 << v for v in consumed)
        self._ordinary_sources = tuple(sorted({sources[0] for sources, _, _ in word.program
                                               if len(sources) == 1}))
        self._ordinary_consumed = sum(1 << v for v in self._ordinary_sources)

    def _find_event(self, mask):
        immediate = self._event_at(mask)
        if immediate is not None:
            self._remember_hit(mask, (1, 0, immediate))
            return
        best = None
        for pc, sources, guards in self._markers:
            if any(v not in self._routes and not mask & (1 << v) for v in sources+guards):
                continue
            guides = tuple(self.guide(pc, source, mask) for source in sources)
            guard_guides = None
            for lower, upper in _source_windows(*guides):
                if best is not None:
                    upper = best[0]+1 if upper is None else min(upper, best[0]+1)
                if upper is not None and lower >= upper:
                    break
                if not guards:
                    delay = lower
                else:
                    if guard_guides is None:
                        guard_guides = tuple(self.guide(pc, g, mask) for g in guards)
                    if len(guards) == 1:
                        delay = _next_positive(guard_guides[0], lower)
                    else:
                        result = _intersection(_shift(guard_guides[0], lower),
                                               _shift(guard_guides[1], lower),
                                               None if upper is None else upper-lower)
                        delay = None if result is None else lower+result
                    if delay is not None and upper is not None and delay >= upper:
                        delay = None
                if delay is not None:
                    if best is None or (delay, pc) < best:
                        best = delay, pc
                    break
            if best is not None and best[0] == 1:
                break
        self._remember_hit(mask, (0,) if best is None else (1,)+best)

    def first_event(self, mask, horizon=None):
        # NR's initially-zero-source pruning is not valid here.  A safe NEXT
        # still denotes only a complete pass without any positive delta.
        mask = _natural(mask, 'mask')
        if mask.bit_length() > self.width:
            raise ValueError('mask outside finite-delta component')
        if horizon is not None:
            horizon = _natural(horizon, 'horizon')
            if not horizon:
                return None
        known = self.hits.get(mask)
        if known is not None and known[0] != 2:
            return None if not known[0] or horizon is not None and known[1] >= horizon else known[1:]
        path, visiting, current = [], set(), mask
        known = self.hits.get(current)
        while known is not None and known[0] == 2:
            if current in visiting:
                known = (0,)
                break
            visiting.add(current)
            path.append(current)
            current = known[1]
            known = self.hits.get(current)
            if horizon is not None and len(path) >= horizon and (known is None or known[0] == 2):
                return None
        if known is None:
            if horizon is not None and horizon-len(path) == 1:
                pc, following = self._scan(current)
                if pc is not None:
                    known = self._remember_hit(current, (1, 0, pc))
                elif following == current:
                    known = self._remember_hit(current, (0,))
                else:
                    self._remember_hit(current, (2, following))
                    return None
            else:
                self._find_event(current)
                known = self.hits[current]
        for previous in reversed(path):
            known = (0,) if not known[0] else (1, known[1]+1, known[2])
            self._remember_hit(previous, known)
        return None if not known[0] or horizon is not None and known[1] >= horizon else known[1:]

    def _leaf_rows(self, part, mask):
        """Project existing sparse leaf rows before any numeric composition."""
        coordinates = tuple(self.mapping[v] for v in part.local_to_global)
        qlocal = {i: self._qindex[v] for i, v in enumerate(coordinates) if v in self._qindex}
        if part.word.kind == 5:
            prepared = part.prepare()
            leaf = prepared.flow.resolve(mask)
            changed = []
            for i in part.word.owned:
                output = qlocal.get(i)
                if output is not None:
                    row = tuple((qlocal[j], c) for j, c in leaf.rows[i] if j in qlocal)
                    if row != ((output, 1),):
                        changed.append((output, row))
            return tuple(changed)
        return tuple(sorted(_ordinary_rows(part.word.program, qlocal).items()))

    def _project_matrix(self, part, matrix):
        coordinates = tuple(self.mapping[v] for v in part.local_to_global)
        local = tuple((i, self._qindex[v]) for i, v in enumerate(coordinates) if v in self._qindex)
        rows = []
        for i, output in local:
            if i not in part.word.owned:
                continue
            values = matrix.array[i]
            row = tuple((q, int(coefficient)) for j, q in local if (coefficient := values[j]))
            if row != ((output, 1),):
                rows.append((output, row))
        return rows

    def _uniform_projection(self, delay):
        count = len(self.resources)
        known = self._uniform
        if known is None:
            finite, rows = frozenset(self.finite), []
            for pc, row in enumerate(self.word.program):
                sources, guards, _ = row
                if len(sources) == 1 and sources[0] in self._qindex:
                    if guards or pc not in finite:
                        self._uniform = False
                        return None
                    rows.append(row)
            known = self._uniform = ([_ordinary_rows(rows, self._qindex)],
                                     _UNIFORM_LADDER_BYTES, False, 0, {})
        if known is False:
            return None
        powers, room, stable, previous, cached = known
        # Finite producers are acyclic. Each consumed coordinate has zero
        # diagonal; unconsumed coordinates are absorbing. The power stabilizes
        # after at most |Q| passes, including for arbitrarily distant events.
        exponent = min(delay, count)
        if exponent == previous:
            return cached
        power, result, remaining, bit = powers[0], {}, exponent, 0
        while remaining:
            if remaining & 1:
                _compose(result, power.items())
            remaining >>= 1
            if not remaining:
                break
            bit += 1
            if bit < len(powers):
                power = powers[bit]
                continue
            if stable:
                result = power
                break
            following = power.copy()
            _compose(following, power.items())
            if following == power:
                if bit == len(powers):
                    stable = True
                result = power
                break
            # Retain a contiguous ladder. Once a power does not fit, higher
            # powers are temporary so a long event cannot grow the cache.
            if room and previous:
                owned = runtime_bytes(following)
                if owned <= room:
                    powers.append(following)
                    room -= owned
                    self._uniform = powers, room, stable, previous, cached
                    if (journal := self.word.pool._journal) is not None:
                        journal.retained += owned
                else:
                    room = 0
            power = following
        self._uniform = powers, room, stable, exponent, result
        return result

    def _projection(self, mask, delay):
        known = self.projections.get(mask)
        if known is not None:
            return known
        changed = (self._uniform_projection(delay)
                   if delay >= 2 and len(self.resources) <= 48 and len(self.word.program) <= 256 else None)
        if changed is None:
            changed = self._segmented_projection(mask, delay)
        if delay:
            # Conditional leaves may have removed columns proved zero while
            # an unconditional backend retains them.  Canonicalize on this
            # observed input face before sharing the safe operator.
            positive = {i for i, v in enumerate(self.resources) if mask & (1 << v)}
            canonical = {}
            for i in range(len(self.resources)):
                row = tuple((j, coefficient) for j, coefficient in changed.get(i, ((i, 1),))
                            if j in positive)
                if row != ((i, 1),):
                    canonical[i] = row
            changed = canonical
        known = get_operator(self.word.pool, len(self.resources), tuple(sorted(changed.items())))
        self._remember_fact(self.projections, 96, mask, known)
        return known

    def _segmented_projection(self, mask, delay):
        changed = {}
        if delay and self.background is not None:
            from finite_d0 import get_plan

            for part in self.background.parts:
                if not any(self.mapping[part.local_to_global[i]] in self._qindex for i in part.word.owned):
                    continue
                finite = get_plan(part.word)
                if finite is None:
                    raise AssertionError('quantitative source has no finite ordinary plan')
                current, remaining = self._local_mask(mask, part), delay
                while remaining:
                    prefix = finite.prefixes.get(current)
                    if prefix is not None and remaining >= prefix[0]:
                        _compose(changed, self._project_matrix(part, prefix[2]))
                        break
                    event = finite.first_event(current, remaining)
                    if event is None:
                        break
                    before = finite._background_mask(current, event[0])
                    _compose(changed, self._leaf_rows(part, before))
                    link = finite._link(current, event)
                    remaining -= event[0]+1
                    current = link[1]
        return changed

    def _run(self, values, abstract):
        result, first = list(values), None
        before = _mask(values)
        calendar = self._calendar(before) if self._pass_readers is not False else None
        rows = enumerate(self.word.program) if calendar is None else calendar
        for pc, (sources, guards, targets) in rows:
            a = sources[0]
            amount = result[a]
            if not amount or guards and (not result[guards[0]] or len(guards) == 2 and not result[guards[1]]):
                continue
            if len(sources) == 2:
                b = sources[1]
                if result[b] < amount:
                    amount = result[b]
                if not amount:
                    continue
                if first is None:
                    first = pc
                result[a] -= amount
                result[b] -= amount
            else:
                result[a] = 0
            for target in targets:
                result[target] = 1 if abstract and target not in self._qindex else result[target]+amount
            if calendar is not None and calendar.readers is not None:
                calendar.wake(targets)
        following = _mask(result)
        old = self.hits.get(before)
        if old is None or old[0] == 2:
            self._remember_hit(before, (1, 0, first) if first is not None else
                               (0,) if before == following else (2, following))
        return tuple(result)

    def _pass(self, values, abstract=False):
        return self._run(values, abstract)

    def _hybrid_pass(self, quantities, mask):
        """Keep exact Q quantities and positivity outside Q, without a full vector."""
        result, before, first = list(quantities), mask, None
        qindex = self._qindex
        calendar = self._calendar(mask) if self._pass_readers is not False else None
        rows = enumerate(self.word.program) if calendar is None else calendar
        for pc, (sources, guards, targets) in rows:
            if guards and (not mask & (1 << guards[0]) or
                           len(guards) == 2 and not mask & (1 << guards[1])):
                continue
            a = sources[0]
            qa = qindex.get(a)
            if qa is None:
                # Numeric ancestry guarantees an ordinary source outside Q
                # cannot feed Q. Only its positivity is needed here.
                if not mask & (1 << a):
                    continue
                mask &= ~(1 << a)
                for target in targets:
                    mask |= 1 << target
                if calendar is not None and calendar.readers is not None:
                    calendar.wake(targets)
                continue
            else:
                amount = result[qa]
                if len(sources) == 2:
                    b = sources[1]
                    qb = qindex[b]
                    if result[qb] < amount:
                        amount = result[qb]
                if not amount:
                    continue
                if len(sources) == 2:
                    if first is None:
                        first = pc
                    result[qa] -= amount
                    result[qb] -= amount
                    if not result[qa]:
                        mask &= ~(1 << a)
                    if not result[qb]:
                        mask &= ~(1 << b)
                else:
                    result[qa] = 0
                    mask &= ~(1 << a)
            for target in targets:
                qt = qindex.get(target)
                if qt is not None:
                    result[qt] += amount
                mask |= 1 << target
            if calendar is not None and calendar.readers is not None:
                calendar.wake(targets)
        old = self.hits.get(before)
        if old is None or old[0] == 2:
            self._remember_hit(before, (1, 0, first) if first is not None else
                               (0,) if before == mask else (2, mask))
        return tuple(result), mask

    def _boolean_after(self, mask, delay):
        # Quantities Q are supplied by the compact projection.  Their ordinary
        # components need no second mask traversal or scatter here.
        if delay:
            from finite_d0 import get_plan
            for part, outputs in self._boolean_parts:
                local = self._local_mask(mask, part)
                finite = get_plan(part.word)
                following = (finite.mask_after(local, delay) if finite is not None else
                             part.prepare().mask_after(local, delay))
                for local, variable in outputs:
                    bit = 1 << variable
                    mask = mask | bit if following & (1 << local) else mask & ~bit
        return mask

    def _background_zero(self, mask, variable):
        if not mask & (1 << variable):
            return 0
        route = self._routes.get(variable)
        if route is None:
            return None
        from finite_d0 import get_plan
        owner, local = route
        part = self.background.parts[owner]
        current = self._local_mask(mask, part)
        finite = get_plan(part.word)
        return (finite.first_zero(current, local) if finite is not None else
                part.prepare().first_zero(current, local))

    def _background_apply(self, values, steps):
        if (not steps or self.background is None or
                not any(values[v] for v in self._ordinary_sources)):
            return values
        if self._shadow_execution is None:
            if self.background._execution is None:
                self.background._prepare()
            self._shadow_execution = tuple(
                (tuple(self.mapping[v] for v in mapping), prepared, group,
                 self.background.parts[index].word.owned)
                for index, mapping, prepared, group in self.background._execution)
        reused = [{} for _ in range(self.background._repeated)]
        output = list(values)
        read = values.__getitem__
        for coordinates, prepared, group, owned in self._shadow_execution:
            local = tuple(map(read, coordinates))
            if group < 0:
                result = prepared._apply(local, steps)
            else:
                result = reused[group].get(local)
                if result is None:
                    result = reused[group][local] = prepared._apply(local, steps)
            if len(owned) == len(coordinates):
                for variable, value in zip(coordinates, result):
                    output[variable] = value
            else:
                for i in owned:
                    output[coordinates[i]] = result[i]
        return tuple(output)

    def first_zero(self, values, variable):
        values, variable = _vector(values, self.width), _natural(variable, 'variable')
        if variable >= self.width:
            raise ValueError('variable outside finite-delta component')
        return self._first_zero(values, variable)

    def _first_zero(self, values, variable):
        if not values[variable]:
            return 0
        if not self._consumed & (1 << variable):
            return None
        mask = _mask(values)
        quantities = tuple(values[v] for v in self.resources)
        elapsed = 0
        while True:
            event = self.first_event(mask, 1)
            if event is None:
                known = self.hits.get(mask)
                if known is not None and known[0] == 2 and not known[1] & (1 << variable):
                    return elapsed+1
                zero = self._background_zero(mask, variable)
                event = self.first_event(mask, zero)
                if event is None:
                    return None if zero is None else elapsed+zero
                delay = event[0]
                quantities = self._projection(mask, delay).apply(quantities)
                following = self.endpoints.get(mask)
                if following is None:
                    following = self._boolean_after(mask, delay)
                    for v, value in zip(self.resources, quantities):
                        bit = 1 << v
                        following = following | bit if value else following & ~bit
                    if delay:
                        self._remember_fact(self.endpoints, 98, mask, following)
                mask = following
            else:
                delay = 0
            quantities, mask = self._hybrid_pass(quantities, mask)
            elapsed += delay+1
            if not mask & (1 << variable):
                return elapsed


def get_plan(word):
    known = word.pool._finite_delta.get(word)
    if known is None:
        known = word.pool._finite_delta[word] = FiniteDeltaPlan(word)
        if (journal := word.pool._journal) is not None:
            journal.add(11, known, 256+len(known.mapping)*16+len(known.finite)*72)
    return known


def restore_plan(pool, word, background, mapping, finite, hits, observations, projections,
                 endpoints=None):
    """Validate/adopt a complete RAM checkpoint without observing or compiling."""
    if word.pool is not pool or word in pool._finite_delta or not isinstance(mapping, tuple):
        raise ValueError('duplicate, foreign or invalid finite-delta plan')
    if not isinstance(finite, tuple) or any(type(pc) is not int for pc in finite):
        raise ValueError('invalid finite-delta closure')
    plan = FiniteDeltaPlan(word, background, mapping, finite)
    markers = {pc for pc, _, _ in plan._markers}
    def valid_mask(mask):
        if type(mask) is not int or mask < 0 or mask.bit_length() > word.width:
            raise ValueError('invalid finite-delta cached mask')
    for mask, hit in hits.items():
        valid_mask(mask)
        if not isinstance(hit, tuple) or not hit or type(hit[0]) is not int:
            raise ValueError('invalid finite-delta event')
        if hit[0] == 0:
            if len(hit) != 1:
                raise ValueError('invalid finite-delta absent event')
        elif hit[0] == 1:
            if (len(hit) != 3 or type(hit[1]) is not int or hit[1] < 0 or
                    type(hit[2]) is not int or hit[2] not in markers):
                raise ValueError('invalid finite-delta event position')
        elif hit[0] == 2:
            if len(hit) != 2:
                raise ValueError('invalid finite-delta safe successor')
            valid_mask(hit[1])
        else:
            raise ValueError('invalid finite-delta event tag')
    for key, positive in observations.items():
        if (not isinstance(key, tuple) or len(key) != 3 or
                any(type(v) is not int or v < 0 for v in key) or key[0] not in markers or
                key[1] not in word.program[key[0]][0]+word.program[key[0]][1] or
                type(positive) is not int or positive not in (0, 1)):
            raise ValueError('invalid finite-delta observation')
        route = plan._routes.get(key[1])
        if route is None or key[2].bit_length() > background.parts[route[0]].word.width:
            raise ValueError('finite-delta observation has no background owner')
    for mask, operator in projections.items():
        valid_mask(mask)
        if (hits.get(mask, ())[:1] != (1,) or not isinstance(operator, SparseOperator) or
                operator.width != len(plan.resources) or
                pool._finite_delta_ops.get((operator.width, operator.rows)) is not operator or
                not hits[mask][1] and operator.rows):
            raise ValueError('invalid finite-delta safe projection')
        if hits[mask][1]:
            changed = dict(operator.rows)
            positive = {i for i, v in enumerate(plan.resources) if mask & (1 << v)}
            if (any(j not in positive for _, row in operator.rows for j, _ in row) or
                    any(i not in positive and i not in changed for i in range(len(plan.resources)))):
                raise ValueError('noncanonical finite-delta input face projection')
    for mask, following in (endpoints or {}).items():
        valid_mask(mask)
        valid_mask(following)
        if hits.get(mask, ())[:1] != (1,) or not hits[mask][1] or mask not in projections:
            raise ValueError('finite-delta endpoint lacks a safe positive jump')
        changed = dict(projections[mask].rows)
        for i, variable in enumerate(plan.resources):
            positive = (bool(mask & (1 << variable)) if i not in changed else
                        any(mask & (1 << plan.resources[j]) for j, _ in changed[i]))
            if positive != bool(following & (1 << variable)):
                raise ValueError('finite-delta endpoint differs from quantitative projection')
    plan.hits.update(hits)
    plan.observations.update(observations)
    plan.projections.update(projections)
    plan.endpoints.update(endpoints or {})
    pool._finite_delta[word] = plan
    return plan


__all__ = ['FiniteDeltaPlan', 'SparseOperator', 'closure', 'numeric_variables',
           'get_plan', 'get_operator', 'restore_plan']
