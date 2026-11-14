"""Optional exact instruction calendars over an already populated D0 graph.

The query object belongs to a Word, never just to its shared matrix/support.
No node or compiler leaf gains a field.  No method populates a trajectory.
Infinity is derived from one shared cycle footprint, without per-mask entries.
"""
from operator import index
from array import array
from bisect import bisect_right


def _natural(value):
    if isinstance(value, bool):
        raise ValueError('expected a nonnegative integer')
    value = index(value)
    if value < 0:
        raise ValueError('expected a nonnegative integer')
    return value


class ActivityQueries:
    __slots__ = ('word', 'graph', 'rows', 'cycles', 'producers', 'supplies',
                 'produced', 'scanned_passes')

    def __init__(self, word, graph=None):
        if word.family != 'D0':
            raise ValueError('expected a D0 Word')
        if graph is None:
            prepared = word.prepare()
            graph = getattr(prepared, 'flow', None) or prepared.support
        if graph.width != word.width:
            raise ValueError('activity graph has a different coordinate width')
        self.word, self.graph = word, graph
        self.rows = tuple((1 << source[0], sum(1 << v for v in guards),
                           sum(1 << v for v in targets))
                          for source, guards, targets in word.program)
        self.cycles, self.producers, self.supplies = {}, {}, {}
        self.produced = 0
        for _, _, targets in self.rows:
            self.produced |= targets
        self.scanned_passes = 0

    def _journal(self):
        pool = self.word.pool
        cache = getattr(pool, '_activities', None)
        if (journal := pool._journal) is not None and cache is not None and cache.get(self.word) is self:
            return journal

    def _node(self, mask):
        if mask.bit_length() > self.word.width:
            raise ValueError('mask outside component')
        try:
            return self.graph.nodes[mask]
        except KeyError:
            raise LookupError('activity queries require an already populated trajectory') from None

    def _active(self, mask):
        node, active, state = self.graph.nodes[mask], 0, mask
        for pc, (source, guards, targets) in enumerate(self.rows):
            if state & source and state & guards == guards:
                active |= 1 << pc
                state = (state & ~source) | targets
        if state != node.successor:
            raise ValueError('activity Word and populated graph disagree')
        self.scanned_passes += 1
        return active

    def cycle_activity(self, mask):
        """PC bitset for instructions with infinitely many positive transfers."""
        mask = _natural(mask)
        node = self._node(mask)
        states = node.cycle.states
        key = states[0]
        known = self.cycles.get(key)
        if known is None:
            active, produced = 0, 0
            for state in states:
                active |= self._active(state)
            remaining = active
            while remaining:
                bit = remaining & -remaining
                remaining ^= bit
                produced |= self.rows[bit.bit_length()-1][2]
            known = self.cycles[key] = active, produced
            if (journal := self._journal()) is not None:
                journal.activity(self.word, owned=32+known.__sizeof__()+active.__sizeof__()+produced.__sizeof__())
        return known[0]

    def last_supply(self, mask, variable):
        """None=infinite; (0,-1)=never; otherwise (1-based pass, original PC)."""
        mask, variable = _natural(mask), _natural(variable)
        if variable >= self.word.width:
            raise ValueError('variable outside component')
        node = self._node(mask)
        if not self.produced >> variable & 1:
            return 0, -1
        key = mask, variable
        known = self.supplies.get(key)
        if known is not None:
            return known
        self.cycle_activity(mask)
        if self.cycles[node.cycle.states[0]][1] >> variable & 1:
            return None
        if not node.distance:
            return 0, -1
        producers = self.producers.get(variable)
        if producers is None:
            producers = self.producers[variable] = sum(1 << pc for pc, row in enumerate(self.rows)
                                                      if row[2] >> variable & 1)
            if (journal := self._journal()) is not None:
                journal.add(None, producers)
        state, elapsed, last = mask, 0, (0, -1)
        while self.graph.nodes[state].distance:
            if elapsed:
                suffix = self.supplies.get((state, variable))
                if suffix is not None:
                    if suffix[0]:
                        last = elapsed+suffix[0], suffix[1]
                    break
            hit = self._active(state) & producers
            if hit:
                last = elapsed+1, hit.bit_length()-1
            elapsed += 1
            state = self.graph.nodes[state].successor
        self.supplies[key] = last
        if (journal := self._journal()) is not None:
            journal.activity(self.word, owned=32+key.__sizeof__()+last.__sizeof__())
        return last

    def snapshot(self):
        return (1, tuple((mask, value[0]) for mask, value in sorted(self.cycles.items())),
                tuple((mask, variable, value[0], value[1] if value[0] else None)
                      for (mask, variable), value in sorted(self.supplies.items())))

    @classmethod
    def restore(cls, word, snapshot, graph=None):
        if not isinstance(snapshot, tuple) or len(snapshot) != 3 or type(snapshot[0]) is not int or snapshot[0] != 1:
            raise ValueError('unsupported activity snapshot')
        result = cls(word, graph)
        seen = set()
        for entry in snapshot[1]:
            if not isinstance(entry, tuple) or len(entry) != 2:
                raise ValueError('invalid cycle activity entry')
            mask, active = map(_natural, entry)
            node = result._node(mask)
            if mask != node.cycle.states[0] or mask in seen or result.cycle_activity(mask) != active:
                raise ValueError('invalid cycle activity certificate')
            seen.add(mask)
        seen = set()
        for entry in snapshot[2]:
            if not isinstance(entry, tuple) or len(entry) != 4:
                raise ValueError('invalid finite supply entry')
            mask, variable, step = map(_natural, entry[:3])
            pc = -1 if entry[3] is None else _natural(entry[3])
            key = mask, variable
            if ((not step) != (pc == -1) or key in seen or
                    result.last_supply(mask, variable) != (step, pc) or key not in result.supplies):
                raise ValueError('invalid finite supply certificate')
            seen.add(key)
        return result


class EventGraph:
    """Two bounded-degree nodes per PC, stored in two packed integer arrays.

    Nodes0..count-1 are positive firings; the remaining nodes are source
    gates.  A conditional gate can pass its packet to the next consumer.
    Gate-only cycles represent waiting, NOT infinite positive activity.
    """
    __slots__ = ('first', 'second', 'count', 'sentinel', 'code')

    def __init__(self, count):
        self.count = count
        self.code = 'I' if 2*count < (1 << 32)-1 else 'Q'
        self.sentinel = (1 << (8*array(self.code).itemsize))-1
        self.first = array(self.code, [self.sentinel])*(2*count)
        self.second = array(self.code, [self.sentinel])*(2*count)


def event_graph(program):
    """Linear-size overapproximation of ordered positive-transfer events.

    Changing guards do not yield fixed linear kernels or fixed response ages.
    No conditional-consumer Cartesian product is materialized.
    """
    program = tuple(program)
    if any(len(row[0]) != 1 or len(row[1]) > 2 or len(row[2]) > 2 for row in program):
        raise ValueError('expected D0 instructions')
    graph = EventGraph(len(program))
    consumers = {}
    for pc, ((source,), _, _) in enumerate(program):
        consumers.setdefault(source, []).append(pc)
    m = graph.count
    for candidates in consumers.values():
        for j, pc in enumerate(candidates):
            graph.first[m+pc] = pc
            if program[pc][1]:
                graph.second[m+pc] = m+candidates[(j+1) % len(candidates)]
    for pc, (_, _, targets) in enumerate(program):
        slot = 0
        for variable in targets:
            candidates = consumers.get(variable)
            if candidates:
                following = candidates[bisect_right(candidates, pc) % len(candidates)]
                (graph.first if slot == 0 else graph.second)[pc] = m+following
                slot += 1
    return graph


def finite_pcs(program):
    """Sufficient all-input finite-activity certificate; exact if unguarded."""
    graph = event_graph(program)
    n, missing, code = len(graph.first), graph.sentinel, graph.code
    indices = array(code, [missing])*n
    low, component = array(code, [0])*n, array(code, [0])*n
    active = bytearray(n)
    stack, dfs, edge = array(code), array(code), bytearray()
    productive = bytearray()
    serial = 0
    # Iterative Tarjan: no Python recursion limit or quadratic edge expansion.
    for root in range(n):
        if indices[root] != missing:
            continue
        indices[root] = low[root] = serial
        serial += 1
        stack.append(root); active[root] = 1; dfs.append(root); edge.append(0)
        while dfs:
            v = dfs[-1]
            if edge[-1] < 2:
                target = (graph.first if edge[-1] == 0 else graph.second)[v]
                edge[-1] += 1
                if target == missing:
                    continue
                if indices[target] == missing:
                    indices[target] = low[target] = serial
                    serial += 1
                    stack.append(target); active[target] = 1; dfs.append(target); edge.append(0)
                elif active[target] and indices[target] < low[v]:
                    low[v] = indices[target]
            else:
                dfs.pop(); edge.pop()
                if low[v] == indices[v]:
                    count, fires = 0, False
                    while True:
                        member = stack.pop(); active[member] = 0
                        component[member] = len(productive)
                        count += 1; fires |= member < graph.count
                        if member == v:
                            break
                    productive.append(fires and count > 1)
                if dfs and low[v] < low[dfs[-1]]:
                    low[dfs[-1]] = low[v]
    infinite = bytearray(n)
    queue = array(code)
    for v in range(n):
        if productive[component[v]]:
            infinite[v] = 1; queue.append(v)
    for v in queue:
        for target in (graph.first[v], graph.second[v]):
            if target != missing and not infinite[target]:
                infinite[target] = 1; queue.append(target)
    return tuple(pc for pc in range(graph.count) if not infinite[pc])
