"""Flat components whose two sources of every delta are never replenished.

Numeric work belongs to the ordinary D0 background.  Event observations retain
only positivity, while first-zero queries retain quantities only for resources.
"""
from math import gcd
from array import array
from collections.abc import Mapping, MutableMapping

from d0 import _natural, _vector, Evaluation
from l0_projection import mask_code, observation


_GROUP_OBSERVATIONS = 16


def eligible(program):
    targets = {v for _, _, out in program for v in out}
    return all(not targets.intersection(src) for src, _, _ in program if len(src) == 2)


def _mask(values):
    return sum(1 << i for i, value in enumerate(values) if value)


def _boolean(rows, mask, count=None):
    for source, guards, targets in rows if count is None else rows[:count]:
        bit = 1 << source[0]
        if mask & bit and (not guards or mask & (1 << guards[0]) and
                           (len(guards) == 1 or mask & (1 << guards[1]))):
            mask &= ~bit
            for target in targets:
                mask |= 1 << target
    return mask


def _first_bit(bits):
    return (bits & -bits).bit_length()-1


def _constant(value):
    return 0, 1, 0, int(bool(value))


class _Pieces:
    """Temporary finite phases, followed by one periodic D0 observation."""
    __slots__ = ('phases',)

    def __init__(self, phases):
        self.phases = tuple(phases)


def _advance(guide, amount):
    """Move the origin of a periodic guide without expanding elapsed time."""
    mu, period, prefix, cycle = guide
    if amount < mu:
        return mu-amount, period, prefix >> amount, cycle
    phase = (amount-mu) % period
    if phase:
        cycle = (cycle >> phase) | ((cycle & ((1 << phase)-1)) << (period-phase))
    return 0, period, 0, cycle


def _prefix_bits(guide, length):
    mu, period, prefix, cycle = guide
    if length <= mu:
        return prefix & ((1 << length)-1)
    amount = length-mu
    if not cycle:
        return prefix
    turns, rest = divmod(amount, period)
    # A geometric sum repeats a bit word without a Python loop per period.
    repeated = cycle*((1 << (turns*period))-1)//((1 << period)-1) if turns else 0
    return prefix | ((repeated | ((cycle & ((1 << rest)-1)) << (turns*period))) << mu)


def _first_false(guide):
    if isinstance(guide, _Pieces):
        for start, length, part in guide.phases:
            result = _first_false(part)
            if result is not None and (length is None or result < length):
                return start+result
        return None
    mu, period, prefix, cycle = guide
    missing = ((1 << mu)-1) ^ prefix
    if missing:
        return _first_bit(missing)
    missing = ((1 << period)-1) ^ cycle
    return mu+_first_bit(missing) if missing else None


def _next_positive(guide, lower=0):
    if isinstance(guide, _Pieces):
        for start, length, part in guide.phases:
            if length is not None and lower >= start+length:
                continue
            result = _next_positive(part, max(0, lower-start))
            if result is not None and (length is None or result < length):
                return start+result
        return None
    mu, period, prefix, cycle = guide
    if lower < mu:
        remaining = prefix >> lower
        if remaining:
            return lower+_first_bit(remaining)
        lower = mu
    if not cycle:
        return None
    phase = (lower-mu) % period
    remaining = cycle >> phase
    return lower+_first_bit(remaining) if remaining else lower+period-phase+_first_bit(cycle)


def _intersection(first, second, upper=None):
    """First simultaneous true bit of two eventually periodic observations."""
    if isinstance(first, _Pieces) or isinstance(second, _Pieces):
        left = first.phases if isinstance(first, _Pieces) else ((0, None, first),)
        right = second.phases if isinstance(second, _Pieces) else ((0, None, second),)
        i = j = 0
        while i < len(left) and j < len(right):
            a, alen, ag = left[i]
            b, blen, bg = right[j]
            start = max(a, b)
            ends = tuple(v for v in (None if alen is None else a+alen,
                                    None if blen is None else b+blen, upper) if v is not None)
            end = min(ends) if ends else None
            if end is None or start < end:
                result = _intersection(_advance(ag, start-a), _advance(bg, start-b),
                                       None if end is None else end-start)
                if result is not None:
                    return start+result
            if end is None or upper is not None and end >= upper:
                return None
            if alen is not None and a+alen == end:
                i += 1
            if blen is not None and b+blen == end:
                j += 1
        return None
    if first[:2] == second[:2]:
        combined = first[0], first[1], first[2] & second[2], first[3] & second[3]
        result = _next_positive(combined)
        return result if result is not None and (upper is None or result < upper) else None
    start = max(first[0], second[0])
    length = start if upper is None else min(start, upper)
    bits = _prefix_bits(first, length) & _prefix_bits(second, length)
    if bits:
        return _first_bit(bits)
    if upper is not None and start >= upper:
        return None
    a, p, _, x = first
    b, q, _, y = second
    if not x or not y:
        return None
    if x == (1 << p)-1:
        result = _next_positive(second, start)
        return result if upper is None or result < upper else None
    if y == (1 << q)-1:
        result = _next_positive(first, start)
        return result if upper is None or result < upper else None
    lower = max(_next_positive(first, start), _next_positive(second, start))
    if upper is not None and lower >= upper:
        return None
    if x & (1 << ((lower-a) % p)) and y & (1 << ((lower-b) % q)):
        return lower
    divisor = gcd(p, q)
    modulus = p*(q//divisor)
    inverse = pow(p//divisor, -1, q//divisor) if q != divisor else 0
    buckets = {}
    while y:
        bit = y & -y
        residue = (b+bit.bit_length()-1) % q
        buckets.setdefault(residue % divisor, []).append(residue)
        y ^= bit
    best = upper
    while x:
        bit = x & -x
        left = (a+bit.bit_length()-1) % p
        for right in buckets.get(left % divisor, ()):
            value = (left+p*(((right-left)//divisor*inverse) % (q//divisor))) % modulus
            if value < start:
                value += (start-value+modulus-1)//modulus*modulus
            if best is None or value < best:
                best = value
                if best == lower:
                    return best
        x ^= bit
    return best if best != upper else None


def validate_background(word, background, mapping):
    """Validate a saved embedding without separating or compiling the body."""
    ordinary = tuple((0, row) for row in word.program if len(row[0]) == 1)
    mentioned = {v for _, row in ordinary for role in row for v in role}
    if (not isinstance(mapping, tuple) or len(set(mapping)) != len(mapping) or
            set(mapping) != mentioned):
        raise ValueError('nonrenewable background coordinate map differs')
    if not ordinary:
        if background is not None or mapping:
            raise ValueError('empty nonrenewable background must be identity')
        return True
    if background is None or background.width != len(mapping):
        raise ValueError('invalid nonrenewable background width')
    inverse = {v: i for i, v in enumerate(mapping)}
    projected = [[] for _ in background.parts]
    for _, row in ordinary:
        route = background._routes[inverse[row[0][0]]]
        if route is None:
            raise ValueError('background source has no owner')
        owner = route[0]
        for role in row:
            for v in role:
                other = background._routes[inverse[v]]
                if other is not None and other[0] != owner:
                    raise ValueError('background splits dependent instructions')
        projected[owner].append(tuple(tuple(sorted(role)) for role in row))
    for part, rows in zip(background.parts, projected):
        if part.family != 'D0':
            raise ValueError('nonrenewable background must be D0')
        coordinates = tuple(mapping[v] for v in part.local_to_global)
        lifted = tuple(tuple(tuple(sorted(coordinates[v] for v in role)) for role in row)
                       for row in part.word.program)
        if lifted != tuple(rows):
            raise ValueError('nonrenewable background differs from ordinary body')
    return True


class _PassCalendar:
    """Instruction-order agenda, with linear-size immutable reader indices."""
    __slots__ = ('program', 'readers', 'pending', 'pc', 'mask')

    def __init__(self, program, readers, pending, mask):
        self.program, self.readers, self.pending = program, readers, pending
        self.pc, self.mask = -1, mask

    def __iter__(self):
        previous, consecutive = -2, 0
        while self.pending:
            bit = self.pending & -self.pending
            self.pending ^= bit
            self.pc = bit.bit_length()-1
            consecutive = consecutive+1 if self.pc == previous+1 else 1
            previous = self.pc
            yield self.pc, self.program[self.pc]
            # A forward chain can start sparse and activate every following
            # instruction. Return to a C-level enumeration in that dense tail.
            if consecutive == 8:
                # One bounded performance hint, never a numeric result or an
                # event fact: either execution strategy is exact on any face.
                self.readers[2] = self.mask
                self.readers = None
                yield from enumerate(self.program[self.pc+1:], self.pc+1)
                return

    def wake(self, targets):
        pending, pc = self.pending, self.pc
        offsets, readers, _ = self.readers
        for target in targets:
            for index in range(offsets[target], offsets[target+1]):
                reader = readers[index]
                if reader > pc:
                    pending |= 1 << reader
        self.pending = pending


class _Routes(Mapping):
    """Dense coordinate directory sharing the background's route records."""
    __slots__ = ('_entries', '_count')

    def __init__(self, routes, width):
        entries = [None]*width
        for variable, route in routes.items():
            entries[variable] = route
        self._entries, self._count = tuple(entries), len(routes)

    def __len__(self):
        return self._count

    def __iter__(self):
        return (v for v, route in enumerate(self._entries) if route is not None)

    def get(self, variable, default=None):
        if 0 <= variable < len(self._entries):
            route = self._entries[variable]
            if route is not None:
                return route
        return default

    def __getitem__(self, variable):
        route = self.get(variable)
        if route is None:
            raise KeyError(variable)
        return route

    def __contains__(self, variable):
        return self.get(variable) is not None


class _CutObservations(MutableMapping):
    """Store long observation streams with one key per reader and local mask."""
    __slots__ = ('_rows',)

    def __init__(self, records):
        self._rows = {}
        self.update(records)

    def reader(self, cut, variable):
        return self._rows.setdefault((cut, variable), {})

    def __getitem__(self, key):
        cut, variable, state = key
        return self._rows[cut, variable][state]

    def __setitem__(self, key, value):
        cut, variable, state = key
        self.reader(cut, variable)[state] = value

    def __delitem__(self, key):
        cut, variable, state = key
        row = self._rows[cut, variable]
        del row[state]
        if not row:
            del self._rows[cut, variable]

    def __len__(self):
        return sum(map(len, self._rows.values()))

    def __iter__(self):
        for (cut, variable), row in self._rows.items():
            for state in row:
                yield cut, variable, state

    def clear(self):
        self._rows.clear()


class EventPlan:
    __slots__ = ('word', 'background', 'mapping', 'hits', 'observations',
                 '_routes', '_counts', '_markers', '_resources', '_consumed',
                 '_pass_readers', '_ordinary_consumed', '_guide_readers')
    _storage_kind, _hit_slot, _observation_slot = 9, 83, 84

    def __init__(self, word, background=None, mapping=None):
        if word.calls or not word.deltas or not eligible(word.program):
            raise ValueError('expected strict nonrenewable flat component')
        from components import _normalize, _split
        if mapping is None:
            events = tuple((0, row) for row in word.program if len(row[0]) == 1)
            local, mapping = _normalize(events)
            background = _split(word.pool, local, len(mapping)) if local else None
        else:
            validate_background(word, background, mapping)
        self.word, self.background, self.mapping = word, background, mapping
        self.hits, self.observations = {}, {}
        self._pass_readers = None if len(word.program) >= 64 else False
        self._guide_readers = None
        routes = ({} if background is None else
                  {mapping[v]: route for v, route in enumerate(background._routes) if route is not None})
        counts = [0]*len(background.parts) if background is not None else []
        self._counts, markers, resources, consumed, ordinary = {}, [], set(), set(), set()
        for pc, row in enumerate(word.program):
            source, guards, _ = row
            consumed.update(source)
            if len(source) == 2:
                for variable in source+guards:
                    route = routes.get(variable)
                    if route is not None:
                        self._counts[pc, route[0]] = counts[route[0]]
                markers.append((pc, source, guards))
                resources.update(source)
            else:
                counts[routes[source[0]][0]] += 1
                ordinary.add(source[0])
        self._routes = (_Routes(routes, word.width)
                        if word.width >= 32 and 2*len(routes) >= word.width else routes)
        self._markers = tuple(markers)
        self._resources = sum(1 << v for v in resources)
        self._consumed = sum(1 << v for v in consumed)
        self._ordinary_consumed = sum(1 << v for v in ordinary)

    @property
    def width(self):
        return self.word.width

    def _learn_event(self, slot, key, owned=0):
        if (journal := getattr(getattr(self.word, 'pool', None), '_journal', None)) is not None:
            journal.fact(self._storage_kind, self, slot, key, owned)

    def _remember_fact(self, records, slot, key, value):
        if (journal := getattr(getattr(self.word, 'pool', None), '_journal', None)) is not None:
            old = records.get(key)
            if old != value or key not in records:
                owned = 32+key.__sizeof__()+value.__sizeof__() if key not in records else 0
                journal.fact(self._storage_kind, self, slot, key, owned)
        records[key] = value
        return value

    def _remember_hit(self, mask, event):
        return self._remember_fact(self.hits, self._hit_slot, mask, event)

    def _local_mask(self, mask, part):
        return sum(1 << i for i, v in enumerate(part.local_to_global)
                   if mask & (1 << self.mapping[v]))

    def _scan(self, mask):
        calendar = self._calendar(mask) if self._pass_readers is not False else None
        rows = enumerate(self.word.program) if calendar is None else calendar
        for pc, (sources, guards, targets) in rows:
            if (not mask & (1 << sources[0]) or
                    guards and (not mask & (1 << guards[0]) or
                                len(guards) == 2 and not mask & (1 << guards[1]))):
                continue
            if len(sources) == 2:
                if mask & (1 << sources[1]):
                    return pc, mask
                continue
            mask &= ~(1 << sources[0])
            for target in targets:
                mask |= 1 << target
            if calendar is not None and calendar.readers is not None:
                calendar.wake(targets)
        return None, mask

    def _calendar(self, mask):
        """Sparse one-pass source calendar; masks and entries are query local.

        A guard becoming positive cannot require another future candidate:
        that candidate was already queued by its positive first source. Only
        newly supplied first sources need waking. Each PC can run once here.
        """
        length = len(self.word.program)
        if length < 64 or (mask & self._consumed).bit_count()*8 >= length:
            return None
        readers = self._pass_readers
        if readers is not None and readers[2] == mask:
            return None
        if readers is None:
            # Compact CSR, without one tuple or wide PC bitset per variable.
            code = 'I' if length.bit_length() <= array('I').itemsize*8 else 'Q'
            offsets = array(code, [0])*(self.width+1)
            for sources, _, _ in self.word.program:
                offsets[sources[0]+1] += 1
            for variable in range(self.width):
                offsets[variable+1] += offsets[variable]
            positions = list(offsets[:-1])
            pcs = array(code, [0])*length
            for pc, (sources, _, _) in enumerate(self.word.program):
                source = sources[0]
                pcs[positions[source]] = pc
                positions[source] += 1
            readers = [offsets, pcs, None]
            self._pass_readers = readers
        offsets, readers_pc, _ = readers
        pending, positive = 0, mask & self._consumed
        while positive:
            bit = positive & -positive
            source = bit.bit_length()-1
            for index in range(offsets[source], offsets[source+1]):
                pending |= 1 << readers_pc[index]
            positive ^= bit
        if pending.bit_count()*4 >= length:
            return None
        return _PassCalendar(self.word.program, readers, pending, mask)

    def _event_at(self, mask):
        return self._scan(mask)[0]

    def guide(self, cut, variable, mask):
        bit = 1 << variable
        if mask & bit and not self._ordinary_consumed & bit:
            return _constant(True)
        route = self._routes.get(variable)
        if route is None:
            return _constant(mask & bit)
        owner, local = route
        part = self.background.parts[owner]
        current = self._local_mask(mask, part)
        count = self._counts[cut, owner]
        # A finite transfer may join otherwise independent clocks.  Its
        # background phases preserve that separation even for this outer
        # irreplenishable-delta query.
        from finite_d0 import get_plan
        finite = get_plan(part.word)
        if finite is not None:
            return finite.observation(count, local, current)
        width, program = part.word.width, part.word.program
        if width >= 17 and width*len(program) <= 16384:
            readers = self._guide_readers
            if readers is None:
                readers = self._guide_readers = {}
            key = cut, variable
            reader = readers.get(key)
            if reader is None and len(readers) < 16:
                if part.word._mask_code is None:
                    part.word._mask_code = mask_code(program)
                reader = readers[key] = observation(part.word._mask_code[1], count, local, width) or False
            if reader:
                guide = reader.guide(current)
                if guide is not None:
                    return guide
        trajectory = part.prepare().trajectory(current)
        mu, period = len(trajectory.prefix), len(trajectory.cycle)
        bits = bytearray((mu+period+7)//8)
        if not count:
            reader = 1 << local
            for index, state in enumerate(trajectory.states):
                if state & reader:
                    bits[index >> 3] |= 1 << (index & 7)
        else:
            observations = self.observations
            if (mu+period >= _GROUP_OBSERVATIONS and type(self) is EventPlan and
                    type(observations) is dict and 4*len(observations) <= mu+period):
                observations = self.observations = _CutObservations(observations)
            grouped = type(observations) is _CutObservations
            records = observations.reader(cut, variable) if grouped else observations
            support = None
            for index, state in enumerate(trajectory.states):
                key = state if grouped else (cut, variable, state)
                positive = records.get(key)
                if positive is None:
                    if support is None:
                        prefix = part.word.program[:count]
                        support = -1 if any(row[1] for row in prefix) else 1 << local
                        if support >= 0:
                            for (source,), _, targets in reversed(prefix):
                                feeds = any(support & (1 << v) for v in targets)
                                support &= ~(1 << source)
                                if feeds:
                                    support |= 1 << source
                    positive = int(bool(state & support)) if support >= 0 else int(bool(
                        _boolean(part.word.program, state, count) & (1 << local)))
                    records[key] = positive
                    self._learn_event(self._observation_slot, (cut, variable, state), 88)
                if positive:
                    bits[index >> 3] |= 1 << (index & 7)
        packed = int.from_bytes(bits, 'little')
        return mu, period, packed & ((1 << mu)-1), packed >> mu

    def first_event(self, mask, horizon=None):
        mask = _natural(mask, 'mask')
        if mask.bit_length() > self.width:
            raise ValueError('mask outside nonrenewable component')
        if horizon is not None:
            horizon = _natural(horizon, 'horizon')
            if not horizon:
                return None
        known = self.hits.get(mask)
        if known is not None and known[0] != 2:
            return None if not known[0] or horizon is not None and known[1] >= horizon else known[1:]
        path, positions, current = [], set(), mask
        known = self.hits.get(current)
        while known is not None and known[0] == 2:
            if current in positions:
                known = (0,)
                break
            positions.add(current)
            path.append(current)
            current = known[1]
            known = self.hits.get(current)
            if (horizon is not None and len(path) >= horizon and
                    (known is None or known[0] == 2)):
                return None
        if known is None:
            if horizon is not None and horizon-len(path) == 1:
                pc, following = self._scan(current)
                if pc is not None:
                    known = self._remember_hit(current, (1, 0, pc))
                elif following == current or all(
                        any(not current & (1 << v) for v in sources) or
                        any(v not in self._routes and not current & (1 << v) for v in guards)
                        for _, sources, guards in self._markers):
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

    def _find_event(self, mask):
        immediate = self._event_at(mask)
        if immediate is not None:
            self._remember_hit(mask, (1, 0, immediate))
            return
        best = None
        for pc, sources, guards in self._markers:
            # A resource absent now can never return. Read-only zero guards are
            # equally conclusive and avoid constructing any guide or matrix.
            if any(not mask & (1 << v) for v in sources):
                continue
            if any(v not in self._routes and not mask & (1 << v) for v in guards):
                continue
            upper = None
            for source in sources:
                bound = _first_false(self.guide(pc, source, mask))
                if bound is not None:
                    upper = bound if upper is None else min(upper, bound)
            if upper == 0:
                continue
            if best is not None:
                upper = best[0]+1 if upper is None else min(upper, best[0]+1)
            if not guards:
                delay = 0
            elif len(guards) == 1:
                delay = _next_positive(self.guide(pc, guards[0], mask))
                if delay is not None and upper is not None and delay >= upper:
                    delay = None
            else:
                delay = _intersection(self.guide(pc, guards[0], mask),
                                      self.guide(pc, guards[1], mask), upper)
            if delay is not None and (best is None or (delay, pc) < best):
                best = delay, pc
                # The complete immediate scan excluded delay zero; markers
                # are in original PC order, so this is also the earliest tie.
                if delay == 1:
                    break
        self._remember_hit(mask, (0,) if best is None else (1,)+best)

    def _background_apply(self, values, steps):
        if not steps or self.background is None:
            return values
        compact = tuple(map(values.__getitem__, self.mapping))
        result = self.background._apply(compact, steps)
        output = list(values)
        for v, value in zip(self.mapping, result):
            output[v] = value
        return tuple(output)

    def _background_mask(self, mask, steps):
        if not steps or self.background is None:
            return mask
        result = mask
        for part in self.background.parts:
            current = self._local_mask(mask, part)
            local = part.prepare().mask_after(current, steps)
            owned = part.word.owned
            changed = current ^ local
            if len(owned) == part.word.width and 4*changed.bit_count() < len(owned):
                while changed:
                    bit = changed & -changed
                    i = bit.bit_length()-1
                    result ^= 1 << self.mapping[part.local_to_global[i]]
                    changed ^= bit
                continue
            for i in owned:
                bit = 1 << self.mapping[part.local_to_global[i]]
                result = result | bit if local & (1 << i) else result & ~bit
        return result

    def _background_zero(self, mask, variable):
        if not mask & (1 << variable):
            return 0
        route = self._routes.get(variable)
        if route is None:
            return None
        owner, local = route
        part = self.background.parts[owner]
        return part.prepare().first_zero(self._local_mask(mask, part), local)

    def _pass(self, values, abstract=False):
        result = list(values)
        first = None
        before = _mask(values)
        calendar = self._calendar(before) if self._pass_readers is not False else None
        rows = enumerate(self.word.program) if calendar is None else calendar
        for pc, (sources, guards, targets) in rows:
            a = sources[0]
            amount = result[a]
            if not amount or guards and (not result[guards[0]] or
                                         len(guards) == 2 and not result[guards[1]]):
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
                result[target] = 1 if abstract else result[target]+amount
            if calendar is not None and calendar.readers is not None:
                calendar.wake(targets)
        known = self.hits.get(before)
        if known is None or known[0] == 2:
            if first is not None:
                self._remember_hit(before, (1, 0, first))
            else:
                following = _mask(result)
                self._remember_hit(before, (0,) if following == before else (2, following))
        return tuple(result)

    def apply(self, values, steps=1):
        values, steps = _vector(values, self.width), _natural(steps, 'steps')
        return self._apply(values, steps)

    def _apply(self, values, steps):
        while steps:
            if steps == 1:
                return self._pass(values)
            event = self.first_event(_mask(values), steps)
            if event is None or event[0] >= steps:
                return self._background_apply(values, steps)
            delay, _ = event
            values = self._pass(self._background_apply(values, delay))
            steps -= delay+1
        return values

    def first_zero(self, values, variable):
        values, variable = _vector(values, self.width), _natural(variable, 'variable')
        if variable >= self.width:
            raise ValueError('variable outside nonrenewable component')
        return self._first_zero(values, variable)

    def _first_zero(self, values, variable):
        if not values[variable]:
            return 0
        if not self._consumed & (1 << variable):
            return None
        resources = self._resources
        # Delta sources are never targets. Ordinary magnitudes can therefore
        # remain in the initial vector until the first abstract transition.
        elapsed = 0
        while True:
            mask = _mask(values)
            immediate = self.first_event(mask, horizon=1)
            if immediate is not None:
                values = self._pass(values, True)
                elapsed += 1
                if not values[variable]:
                    return elapsed
                continue
            known = self.hits.get(mask)
            if known is not None and known[0] == 2 and not known[1] & (1 << variable):
                return elapsed+1
            zero = self._background_zero(mask, variable)
            event = self.first_event(mask, horizon=zero)
            if event is None:
                return None if zero is None else elapsed+zero
            delay, _ = event
            following = self._background_mask(mask, delay)
            if 4*following.bit_count() < len(values):
                selected = [0]*len(values)
                while following:
                    bit = following & -following
                    i = bit.bit_length()-1
                    selected[i] = values[i] if resources & bit else 1
                    following ^= bit
                values = selected
            else:
                values = tuple((value if following & (1 << i) else 0) if resources & (1 << i) else
                               int(bool(following & (1 << i))) for i, value in enumerate(values))
            values = self._pass(values, True)
            elapsed += delay+1
            if not values[variable]:
                return elapsed

    def evaluate(self, values, steps=1, *, stop_variable=None):
        values, steps = _vector(values, self.width), _natural(steps, 'steps')
        first = None if stop_variable is None else self.first_zero(values, stop_variable)
        actual = steps if first is None else min(steps, first)
        return Evaluation(self.apply(values, actual), actual, first,
                          stop_variable is not None and first is not None and first <= steps)


def get_plan(word):
    known = word.pool._nonrenewable.get(word)
    if known is None:
        known = EventPlan(word)
        word.pool._nonrenewable[word] = known
        if (journal := word.pool._journal) is not None:
            journal.add(9, known, 128+len(known.mapping)*16+len(known._markers)*64)
    return known


def restore_plan(pool, word, background, mapping, hits, observations):
    """Adopt snapshot knowledge without decoder/compiler/trajectory replay."""
    if word.pool is not pool or word in pool._nonrenewable:
        raise ValueError('duplicate or foreign nonrenewable plan')
    if not isinstance(mapping, tuple):
        raise ValueError('invalid saved nonrenewable coordinate map')
    plan = EventPlan(word, background, mapping)
    marker_pcs = {pc for pc, _, _ in plan._markers}
    for mask, hit in hits.items():
        if type(mask) is not int or mask < 0 or mask.bit_length() > word.width:
            raise ValueError('invalid cached event mask')
        if not isinstance(hit, tuple) or not hit or type(hit[0]) is not int:
            raise ValueError('invalid cached event result')
        if hit[0] == 0:
            if len(hit) != 1:
                raise ValueError('invalid cached absent event')
        elif hit[0] == 1:
            if (len(hit) != 3 or type(hit[1]) is not int or hit[1] < 0 or
                    type(hit[2]) is not int or hit[2] not in marker_pcs):
                raise ValueError('invalid cached event position')
        elif hit[0] == 2:
            if (len(hit) != 2 or type(hit[1]) is not int or hit[1] < 0 or
                    hit[1].bit_length() > word.width):
                raise ValueError('invalid cached event successor')
        else:
            raise ValueError('invalid cached event tag')
    for key, positive in observations.items():
        if (not isinstance(key, tuple) or len(key) != 3 or
                any(type(v) is not int or v < 0 for v in key) or
                key[0] not in marker_pcs or key[1] >= word.width or
                key[1] not in word.program[key[0]][0]+word.program[key[0]][1] or
                type(positive) is not int or positive not in (0, 1)):
            raise ValueError('invalid cached event observation')
        route = plan._routes.get(key[1])
        if route is None or key[2].bit_length() > background.parts[route[0]].word.width:
            raise ValueError('cached observation has no background owner')
    plan.hits.update(hits)
    if (len(observations) >= _GROUP_OBSERVATIONS and
            4*len({key[:2] for key in observations}) <= len(observations)):
        plan.observations = _CutObservations(observations)
    else:
        plan.observations.update(observations)
    pool._nonrenewable[word] = plan
    return plan


__all__ = ['EventPlan', 'eligible', 'get_plan', 'restore_plan', 'validate_background']
