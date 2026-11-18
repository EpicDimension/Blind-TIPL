"""Finite ordinary transfers over one unchanged D0 background.

Only positivity chooses a segment.  Numeric matrices and finite suffixes are
shared by the pool; input vectors never enter these caches.
"""
from d0 import _natural
from nonrenewable import EventPlan


def closure(program):
    """Least set of rows whose source has no producer outside the set."""
    if any(len(row[0]) != 1 for row in program):
        return ()
    producers, consumers = {}, {}
    for pc, ((source,), _, targets) in enumerate(program):
        consumers.setdefault(source, []).append(pc)
        for target in targets:
            producers.setdefault(target, []).append(pc)
    remaining = {v: len(rows) for v, rows in producers.items()}
    queue = [v for v in consumers if not remaining.get(v, 0)]
    finite = bytearray(len(program))
    for variable in queue:
        for pc in consumers[variable]:
            finite[pc] = 1
            for target in program[pc][2]:
                remaining[target] -= 1
                if not remaining[target] and target in consumers:
                    queue.append(target)
    return tuple(pc for pc, selected in enumerate(finite) if selected)


def validate_background(word, background, mapping, finite):
    """Check a saved embedding without splitting or compiling any program."""
    rows = tuple(row for pc, row in enumerate(word.program) if pc not in finite)
    mentioned = {v for row in rows for role in row for v in role}
    if (not isinstance(mapping, tuple) or any(type(v) is not int for v in mapping) or
            len(set(mapping)) != len(mapping) or set(mapping) != mentioned):
        raise ValueError('finite background coordinate map differs')
    if not rows:
        if background is not None or mapping:
            raise ValueError('empty finite background must be identity')
        return
    if background is None or background.width != len(mapping):
        raise ValueError('invalid finite background width')
    inverse = {v: i for i, v in enumerate(mapping)}
    projected = [[] for _ in background.parts]
    for row in rows:
        route = background._routes[inverse[row[0][0]]]
        if route is None:
            raise ValueError('finite background source has no owner')
        owner = route[0]
        for role in row:
            for variable in role:
                other = background._routes[inverse[variable]]
                if other is not None and other[0] != owner:
                    raise ValueError('finite background splits dependent rows')
        projected[owner].append(tuple(tuple(sorted(role)) for role in row))
    for part, original in zip(background.parts, projected):
        if part.family != 'D0':
            raise ValueError('finite background must be D0')
        coordinates = tuple(mapping[v] for v in part.local_to_global)
        lifted = tuple(tuple(tuple(sorted(coordinates[v] for v in role)) for role in row)
                       for row in part.word.program)
        if lifted != tuple(original):
            raise ValueError('finite background differs from remaining body')


class FinitePlan(EventPlan):
    __slots__ = ('finite', 'links', 'prefixes', 'supplies', '_finite_set',
                 '_supply_variables', '_produced', '_flow', 'fusions', 'zeros',
                 '_fusion_paths')
    _storage_kind, _hit_slot, _observation_slot = 10, 85, 86

    def __init__(self, word, background=None, mapping=None, finite=None):
        if word.family != 'D0':
            raise ValueError('expected flat D0 word')
        expected = word.finite_pcs
        if not expected or finite is not None and finite != expected:
            raise ValueError('invalid finite ordinary closure')
        self.finite, self._finite_set = expected, frozenset(expected)
        from components import _normalize, _split
        if mapping is None:
            events = tuple((0, row) for pc, row in enumerate(word.program)
                           if pc not in self._finite_set)
            local, mapping = _normalize(events)
            background = _split(word.pool, local, len(mapping)) if local else None
        else:
            validate_background(word, background, mapping, self._finite_set)
        self.word, self.background, self.mapping = word, background, mapping
        self.hits, self.observations = {}, {}
        self._pass_readers = None if len(word.program) >= 64 else False
        self._guide_readers = None
        self.links, self.prefixes, self.supplies = {}, {}, {}
        self.fusions, self.zeros = {}, {}
        self._fusion_paths = {}
        self._routes = {}
        if background is not None:
            for owner, part in enumerate(background.parts):
                # Removing the entire least producer closure leaves no finite
                # rows: any such row would already have joined that closure.
                if part.word._finite_pcs is None:
                    part.word._finite_pcs = ()
                for local in part.word.owned:
                    coordinate = part.local_to_global[local]
                    self._routes[mapping[coordinate]] = background._routes[coordinate]
        counts = [0]*len(background.parts) if background is not None else []
        self._counts, markers, consumed = {}, [], set()
        produced, unbounded, ordinary = set(), set(), set()
        for pc, (source, guards, targets) in enumerate(word.program):
            consumed.update(source)
            produced.update(targets)
            if pc in self._finite_set:
                for variable in source+guards:
                    route = self._routes.get(variable)
                    if route is not None:
                        self._counts[pc, route[0]] = counts[route[0]]
                markers.append((pc, source, guards))
            else:
                unbounded.update(targets)
                counts[self._routes[source[0]][0]] += 1
                ordinary.add(source[0])
        self._markers = tuple(markers)
        self._consumed = sum(1 << v for v in consumed)
        self._ordinary_consumed = sum(1 << v for v in ordinary)
        self._supply_variables = frozenset(v for v in range(word.width)
                                          if v not in unbounded)
        self._produced = sum(1 << v for v in produced)
        self._flow = None

    def supply_finite(self, variable):
        variable = _natural(variable, 'variable')
        if variable >= self.width:
            raise ValueError('variable outside finite component')
        return variable in self._supply_variables

    def _scan(self, mask):
        calendar = self._calendar(mask) if self._pass_readers is not False else None
        rows = enumerate(self.word.program) if calendar is None else calendar
        for pc, ((source,), guards, targets) in rows:
            if (not mask & (1 << source) or guards and
                    (not mask & (1 << guards[0]) or
                     len(guards) == 2 and not mask & (1 << guards[1]))):
                continue
            if pc in self._finite_set:
                return pc, mask
            mask &= ~(1 << source)
            for target in targets:
                mask |= 1 << target
            if calendar is not None and calendar.readers is not None:
                calendar.wake(targets)
        return None, mask

    def _background_guide(self, cut, variable, mask):
        route = self._routes.get(variable)
        if route is not None:
            owner, _ = route
            key = cut, owner
            if key not in self._counts:
                self._counts[key] = sum(pc not in self._finite_set and
                    self._routes[row[0][0]][0] == owner
                    for pc, row in enumerate(self.word.program[:cut]))
        return super().guide(cut, variable, mask)

    def observation(self, cut, variable, mask):
        """Positivity at an original instruction cut, without a global orbit."""
        from nonrenewable import _Pieces, _constant, _boolean
        cut, variable, mask = _natural(cut, 'cut'), _natural(variable, 'variable'), self._mask(mask)
        if cut > len(self.word.program) or variable >= self.width:
            raise ValueError('finite observation outside program')
        phases, elapsed = [], 0
        while True:
            event = self.first_event(mask)
            if event is None:
                phases.append((elapsed, None, self._background_guide(cut, variable, mask)))
                return _Pieces(phases)
            link = self._link(mask, event)
            delay = link[0]
            if delay:
                phases.append((elapsed, delay, self._background_guide(cut, variable, mask)))
            before = self._background_mask(mask, delay)
            bit = _boolean(self.word.program, before, cut) & (1 << variable)
            phases.append((elapsed+delay, 1, _constant(bit)))
            elapsed += delay+1
            mask = link[1]

    def _link(self, mask, event):
        known = self.links.get(mask)
        if known is not None:
            return known
        delay, _ = event
        following, supplied = self._background_mask(mask, delay), {}
        calendar = self._calendar(following) if self._pass_readers is not False else None
        rows = enumerate(self.word.program) if calendar is None else calendar
        for pc, ((source,), guards, targets) in rows:
            if (not following & (1 << source) or guards and
                    (not following & (1 << guards[0]) or
                     len(guards) == 2 and not following & (1 << guards[1]))):
                continue
            following &= ~(1 << source)
            for target in targets:
                following |= 1 << target
                if pc in self._finite_set and target in self._supply_variables:
                    supplied[target] = pc
            if calendar is not None and calendar.readers is not None:
                calendar.wake(targets)
        known = delay, following, tuple(sorted(supplied.items()))
        self._remember_fact(self.links, 87, mask, known)
        return known

    def _background_matrix(self, mask, steps):
        pool = self.word.pool
        if not steps or self.background is None:
            return pool._identity(self.width)
        rows = [[int(i == j) for j in range(self.width)] for i in range(self.width)]
        for part in self.background.parts:
            local_mask = self._local_mask(mask, part)
            matrix = part.prepare().power_for(local_mask, steps)
            coordinates = tuple(self.mapping[v] for v in part.local_to_global)
            for local in part.word.owned:
                row = [0]*self.width
                for column, original in enumerate(coordinates):
                    row[original] = int(matrix[local, column])
                rows[coordinates[local]] = row
        return pool._matrix(tuple(tuple(row) for row in rows))

    def _pass_matrix(self, mask):
        if self._flow is None:
            prepared = self.word.prepare()
            if hasattr(prepared, 'flow'):
                self._flow = prepared.flow
            else:
                return self.word.pool._matrix(tuple(tuple(int(v) for v in row)
                                                    for row in prepared.matrix))
        return self._flow._matrix_for(mask)

    def _link_matrix(self, mask, link):
        delay, _, _ = link
        before = self._background_mask(mask, delay)
        matrix = self._pass_matrix(before)
        return matrix.product(self._background_matrix(mask, delay)) if delay else matrix

    def _cache_prefixes(self, path, terminal):
        if not path:
            return
        suffix = self.prefixes.get(terminal)
        if suffix is None:
            suffix = 0, terminal, self.word.pool._identity(self.width)
        for mask, link, matrix in reversed(path):
            if matrix is None:
                matrix = self._link_matrix(mask, link)
            if suffix[0]:
                matrix = suffix[2].product(matrix)
            suffix = link[0]+1+suffix[0], suffix[1], matrix
            self._remember_fact(self.prefixes, 88, mask, suffix)

    def power(self, mask, steps):
        mask, steps = self._mask(mask), _natural(steps, 'steps')
        result, path = None, []
        while steps:
            prefix = self.prefixes.get(mask)
            if prefix is not None and steps >= prefix[0]:
                self._cache_prefixes(path, mask)
                result = prefix[2] if result is None else prefix[2].product(result)
                steps -= prefix[0]
                mask = prefix[1]
                matrix = self._background_matrix(mask, steps)
                return matrix if result is None else matrix.product(result)
            event = self.first_event(mask, steps)
            if event is None:
                if self.hits.get(mask) == (0,):
                    self._cache_prefixes(path, mask)
                matrix = self._background_matrix(mask, steps)
                return matrix if result is None else matrix.product(result)
            link = self._link(mask, event)
            matrix = self._link_matrix(mask, link)
            result = matrix if result is None else matrix.product(result)
            path.append((mask, link, matrix))
            steps -= link[0]+1
            mask = link[1]
        return self.word.pool._identity(self.width) if result is None else result

    def _mask(self, mask):
        mask = _natural(mask, 'mask')
        if mask.bit_length() > self.width:
            raise ValueError('mask outside finite component')
        return mask

    def mask_after(self, mask, steps):
        mask, steps = self._mask(mask), _natural(steps, 'steps')
        if steps == 1:
            self.first_event(mask, 1)
            from nonrenewable import _boolean
            return _boolean(self.word.program, mask)
        while steps:
            prefix = self.prefixes.get(mask)
            if prefix is not None and steps >= prefix[0]:
                return self._background_mask(prefix[1], steps-prefix[0])
            event = self.first_event(mask, steps)
            if event is None:
                return self._background_mask(mask, steps)
            link = self._link(mask, event)
            steps -= link[0]+1
            mask = link[1]
        return mask

    def apply(self, values, steps=1):
        from d0 import _vector
        values, steps = _vector(values, self.width), _natural(steps, 'steps')
        if not steps:
            return values
        mask = sum(1 << i for i, value in enumerate(values) if value)
        return self._apply(values, steps, mask)

    def _apply(self, values, steps, mask):
        if not steps:
            return values
        if steps == 1:
            self.first_event(mask, 1)
            return self._pass_matrix(mask).dot(values)
        path = []
        while steps:
            prefix = self.prefixes.get(mask)
            if prefix is not None and steps >= prefix[0]:
                self._cache_prefixes(path, mask)
                from d0_hot import apply_fused
                fused = apply_fused(self, prefix[1], values, steps-prefix[0], prefix[2])
                if fused is not None:
                    return fused
                return self._background_apply(prefix[2].dot(values), steps-prefix[0])
            event = self.first_event(mask, steps)
            if event is None:
                if self.hits.get(mask) == (0,):
                    self._cache_prefixes(path, mask)
                from d0_hot import apply_fused
                fused = apply_fused(self, mask, values, steps)
                if fused is not None:
                    return fused
                return self._background_apply(values, steps)
            link = self._link(mask, event)
            before = self._background_mask(mask, link[0])
            values = self._pass_matrix(before).dot(self._background_apply(values, link[0]))
            path.append((mask, link, None))
            steps -= link[0]+1
            mask = link[1]
        return values

    def first_zero(self, mask, variable):
        mask, variable = self._mask(mask), _natural(variable, 'variable')
        if variable >= self.width:
            raise ValueError('variable outside finite component')
        if not mask & (1 << variable):
            return 0
        if not self._consumed & (1 << variable):
            return None
        key = mask, variable
        known = self.zeros.get(key, self)
        if known is not self:
            return known
        answer = self._first_zero(mask, variable)
        self._remember_fact(self.zeros, 94, key, answer)
        return answer

    def _first_zero(self, mask, variable):
        if mask & (1 << variable) and not self._consumed & (1 << variable):
            return None
        elapsed = 0
        while mask & (1 << variable):
            immediate = self.first_event(mask, 1)
            if immediate is not None:
                link = self._link(mask, immediate)
                elapsed += 1
                mask = link[1]
                continue
            known = self.hits.get(mask)
            if known is not None and known[0] == 2 and not known[1] & (1 << variable):
                return elapsed+1
            zero = self._background_zero(mask, variable)
            event = self.first_event(mask, zero)
            if event is None:
                return None if zero is None else elapsed+zero
            link = self._link(mask, event)
            elapsed += link[0]+1
            mask = link[1]
        return elapsed

    def evaluate(self, values, steps=1, *, stop_variable=None):
        from d0 import _vector, Evaluation
        values, steps = _vector(values, self.width), _natural(steps, 'steps')
        mask = sum(1 << i for i, value in enumerate(values) if value)
        first = None if stop_variable is None else self.first_zero(mask, stop_variable)
        actual = steps if first is None else min(steps, first)
        return Evaluation(self._apply(values, actual, mask), actual, first,
                          stop_variable is not None and first is not None and first <= steps)

    def last_supply(self, mask, variable):
        mask, variable = self._mask(mask), _natural(variable, 'variable')
        if not self.supply_finite(variable):
            from components import Pending
            raise Pending('variable has a producer outside the finite D0 closure')
        known = self.supplies.get((mask, variable))
        if known is not None:
            return known
        if not self._produced & (1 << variable):
            return 0, -1
        path, current = [], mask
        while (current, variable) not in self.supplies:
            event = self.first_event(current)
            if event is None:
                self._remember_fact(self.supplies, 89, (current, variable), (0, -1))
                break
            link = self._link(current, event)
            path.append((current, link))
            current = link[1]
        result = self.supplies[current, variable]
        for previous, link in reversed(path):
            if result[0]:
                result = result[0]+link[0]+1, result[1]
            else:
                pc = dict(link[2]).get(variable)
                result = (link[0]+1, pc) if pc is not None else (0, -1)
            self._remember_fact(self.supplies, 89, (previous, variable), result)
        return result


def get_plan(word):
    if not word.finite_pcs:
        return None
    known = word.pool._finite.get(word)
    if known is None:
        known = FinitePlan(word, finite=word.finite_pcs)
        word.pool._finite[word] = known
        if (journal := word.pool._journal) is not None:
            journal.add(10, known, 256+len(known.mapping)*16+len(known.finite)*72)
    return known


def restore_plan(pool, word, background, mapping, finite, hits, observations,
                 links, prefixes, supplies):
    """Restore validated snapshot records, never compiling or traversing."""
    if word.pool is not pool or word in pool._finite or not isinstance(mapping, tuple):
        raise ValueError('duplicate, foreign or invalid finite plan')
    if not isinstance(finite, tuple) or any(type(pc) is not int for pc in finite):
        raise ValueError('invalid finite closure')
    plan = FinitePlan(word, background, mapping, finite)
    def mask(value):
        if type(value) is not int or value < 0 or value.bit_length() > word.width:
            raise ValueError('invalid finite cached mask')
    for start, hit in hits.items():
        mask(start)
        if not isinstance(hit, tuple) or not hit or type(hit[0]) is not int:
            raise ValueError('invalid finite event')
        if hit[0] == 0:
            if len(hit) != 1:
                raise ValueError('invalid finite absent event')
        elif hit[0] == 1:
            if (len(hit) != 3 or type(hit[1]) is not int or hit[1] < 0 or
                    type(hit[2]) is not int or hit[2] not in plan._finite_set):
                raise ValueError('invalid finite event position')
        elif hit[0] == 2:
            if len(hit) != 2:
                raise ValueError('invalid finite successor')
            mask(hit[1])
        else:
            raise ValueError('invalid finite event tag')
    for key, positive in observations.items():
        if (not isinstance(key, tuple) or len(key) != 3 or
                any(type(v) is not int or v < 0 for v in key) or
                key[0] > len(word.program) or key[1] >= word.width or
                type(positive) is not int or positive not in (0, 1)):
            raise ValueError('invalid finite observation')
        route = plan._routes.get(key[1])
        if route is None or key[2].bit_length() > background.parts[route[0]].word.width:
            raise ValueError('finite observation has no background owner')
    for start, link in links.items():
        mask(start)
        if (not isinstance(link, tuple) or len(link) != 3 or
                type(link[0]) is not int or link[0] < 0 or not isinstance(link[2], tuple)):
            raise ValueError('invalid finite event link')
        mask(link[1])
        previous = -1
        for entry in link[2]:
            if (not isinstance(entry, tuple) or len(entry) != 2 or
                    any(type(v) is not int for v in entry) or entry[0] <= previous or
                    entry[0] not in plan._supply_variables or entry[1] not in plan._finite_set or
                    entry[0] not in word.program[entry[1]][2]):
                raise ValueError('invalid finite link supply')
            previous = entry[0]
        if hits.get(start, ())[:2] != (1, link[0]):
            raise ValueError('finite link has no matching event')
    for start, prefix in prefixes.items():
        mask(start)
        if (not isinstance(prefix, tuple) or len(prefix) != 3 or
                type(prefix[0]) is not int or prefix[0] <= 0 or
                getattr(prefix[2], 'size', None) != word.width or
                getattr(prefix[2], 'pool', None) is not pool):
            raise ValueError('invalid finite numeric prefix')
        mask(prefix[1])
        if start not in links or hits.get(prefix[1]) != (0,):
            raise ValueError('finite prefix lacks linked terminal')
    endings = {}
    for start in links:
        if start in endings:
            continue
        path, visiting, current = [], set(), start
        while current in links and current not in endings:
            if current in visiting:
                raise ValueError('finite links form a cycle')
            visiting.add(current)
            path.append(current)
            current = links[current][1]
        ending = endings.get(current)
        if ending is None and hits.get(current) == (0,):
            ending = 0, current
        for previous in reversed(path):
            if ending is not None:
                ending = ending[0]+links[previous][0]+1, ending[1]
            endings[previous] = ending
    for start, prefix in prefixes.items():
        if endings.get(start) != prefix[:2]:
            raise ValueError('finite prefix differs from linked suffix')
    for key, answer in supplies.items():
        if (not isinstance(key, tuple) or len(key) != 2 or type(key[1]) is not int or
                key[1] not in plan._supply_variables):
            raise ValueError('invalid finite supply key')
        mask(key[0])
        if (not isinstance(answer, tuple) or len(answer) != 2 or
                any(type(v) is not int for v in answer) or answer[0] < 0 or
                (answer == (0, -1)) != (answer[0] == 0) or
                answer[0] and (answer[1] not in plan._finite_set or
                               key[1] not in word.program[answer[1]][2])):
            raise ValueError('invalid finite last supply')
    for key, answer in supplies.items():
        link = links.get(key[0])
        if link is None:
            expected = (0, -1) if hits.get(key[0]) == (0,) else None
        else:
            suffix = supplies.get((link[1], key[1]))
            if suffix is None:
                expected = None
            elif suffix[0]:
                expected = suffix[0]+link[0]+1, suffix[1]
            else:
                pc = dict(link[2]).get(key[1])
                expected = (link[0]+1, pc) if pc is not None else (0, -1)
        if answer != expected:
            raise ValueError('finite last supply differs from linked suffix')
    plan.hits.update(hits)
    plan.observations.update(observations)
    plan.links.update(links)
    plan.prefixes.update(prefixes)
    plan.supplies.update(supplies)
    pool._finite[word] = plan
    return plan


__all__ = ['FinitePlan', 'closure', 'get_plan', 'restore_plan', 'validate_background']
