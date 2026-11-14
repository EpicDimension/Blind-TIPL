"""Shared finite-horizon terminal orbits, including explicitly open prefixes.

The transition and its epoch signature belong to the caller. No input values,
thresholds or dates are stored here. Closed tails share one segment and cycles
share one sequence. When admission stops, Brent keeps the query exact in O(1)
orbit memory; it still checks every previously unproved terminal.
"""
from dataclasses import dataclass


@dataclass(slots=True)
class _Cycle:
    cycle: tuple
    phase: int
    distance = 0
    terminal = None

    @property
    def end(self):
        return self

    def after(self, count):
        return self.cycle[(self.phase+count) % len(self.cycle)]

    def result(self, count, nodes):
        return self.cycle[(self.phase+count) % len(self.cycle)], None


@dataclass(slots=True)
class _Fixed:
    mask: int
    distance = 0
    terminal = None
    phase = 0

    @property
    def end(self):
        return self

    @property
    def cycle(self):
        return self

    def __len__(self):
        return 1

    def __getitem__(self, index):
        return (self.mask,)[index]

    def __iter__(self):
        yield self.mask

    def after(self, count):
        return self.mask

    def result(self, count, nodes):
        return self.mask, None


@dataclass(slots=True)
class _Terminal:
    terminal: int
    distance = 0
    cycle = ()
    phase = 0

    @property
    def end(self):
        return self

    def after(self, count):
        return self.terminal

    def result(self, count, nodes):
        return self.terminal, (0, nodes[self.terminal].event) if count else None


@dataclass(slots=True)
class _Route:
    distance: int
    segment: tuple
    join: object
    end: object

    @property
    def cycle(self):
        return self.end.cycle

    @property
    def phase(self):
        return self.end.phase

    @property
    def terminal(self):
        return self.end.terminal

    def after(self, count):
        route = self
        while count < route.distance:
            size = route.distance-route.join.distance
            if count < size:
                return route.segment[len(route.segment)-size+count]
            count -= size
            route = route.join
        end = route.end
        if type(end) is _Fixed:
            return end.mask
        if end.terminal is not None:
            return end.terminal
        return end.cycle[(end.phase+count-route.distance) % len(end.cycle)]

    def result(self, count, nodes):
        end = self.end
        terminal = end.terminal
        if terminal is not None:
            if self.distance < count:
                return terminal, (self.distance, nodes[terminal].event)
            if self.distance == count:
                return terminal, None
        route = self
        while count < route.distance:
            size = route.distance-route.join.distance
            if count < size:
                return route.segment[len(route.segment)-size+count], None
            count -= size
            route = route.join
        if type(end) is _Fixed:
            return end.mask, None
        return end.cycle[(end.phase+count-route.distance) % len(end.cycle)], None


@dataclass(slots=True)
class _Node:
    following: int
    event: object
    route: object = None


class EpochGraph:
    __slots__ = ('transition', 'ledger', 'max_nodes', 'buffer_limit', 'nodes',
                 'computations', 'hits', 'route_hits', 'declined', 'bytes')

    def __init__(self, transition, *, ledger=None, max_nodes=4096, buffer_limit=256):
        if any(type(v) is not int or v < 0 for v in (max_nodes, buffer_limit)):
            raise ValueError('invalid terminal-orbit budget')
        self.transition, self.ledger = transition, ledger
        self.max_nodes, self.buffer_limit = max_nodes, buffer_limit
        self.nodes = {}
        self.computations = self.hits = self.route_hits = self.declined = self.bytes = 0

    def _reserve(self, nodes, size):
        if self.ledger is not None and not self.ledger.reserve(nodes, size):
            self.declined += 1
            return False
        self.bytes += size
        return True

    def _next(self, mask):
        node = self.nodes.get(mask)
        if node is not None:
            self.hits += 1
            return node.following, node.event
        following, event = self.transition(mask)
        self.computations += 1
        size = 256+(mask.bit_length()+following.bit_length()+7)//8
        if len(self.nodes) < self.max_nodes and self._reserve(1, size):
            self.nodes[mask] = _Node(following, event)
        return following, event

    def _terminal(self, mask):
        node = self.nodes.get(mask)
        if node is not None and node.route is None and self._reserve(0, 128):
            node.route = _Terminal(mask)
        return None if node is None else node.route

    def _prefix(self, path, join):
        if not path or join is None:
            return
        if any(mask not in self.nodes for mask in path):
            return
        if not self._reserve(0, 144*len(path)+64):
            return
        segment = tuple(path)
        child = join
        for offset in range(len(path)-1, -1, -1):
            route = _Route(child.distance+1, segment, join, join.end)
            self.nodes[path[offset]].route = route
            child = route

    def _cycle(self, path, split):
        if any(mask not in self.nodes for mask in path[split:]):
            return None
        length = len(path)-split
        if not self._reserve(0, 144*length+64):
            return None
        if length == 1:
            fixed = self.nodes[path[split]].route = _Fixed(path[split])
            return fixed
        cycle = tuple(path[split:])
        # Canonical rotation lets independently discovered joins share meaning.
        first = cycle.index(min(cycle))
        cycle = cycle[first:]+cycle[:first]
        for phase, mask in enumerate(cycle):
            self.nodes[mask].route = _Cycle(cycle, phase)
        return self.nodes[path[split]].route

    def _close_cached(self, start, allowed=None):
        path, positions, current = [], {}, start
        while current in self.nodes and (allowed is None or current in allowed):
            node = self.nodes[current]
            if node.route is not None:
                self._prefix(path, node.route)
                return
            if current in positions:
                split = positions[current]
                join = self._cycle(path, split)
                self._prefix(path[:split], join)
                return
            if node.event is not None:
                self._prefix(path, self._terminal(current))
                return
            positions[current] = len(path)
            path.append(current)
            current = node.following

    def _brent(self, mask, count):
        if not count:
            return mask, None
        checkpoint, power, period, at = mask, 1, 0, 0
        start = mask
        while at < count:
            node = self.nodes.get(mask)
            if node is not None and node.route is not None:
                self.route_hits += 1
                result, terminal = node.route.result(count-at, self.nodes)
                return result, None if terminal is None else (at+terminal[0], terminal[1])
            before = mask
            mask, event = self._next(mask)
            if event is not None:
                self._close_cached(start)
                return before, (at, event)
            at += 1
            period += 1
            if mask == checkpoint:
                self._close_cached(start)
                remainder = (count-at) % period
                for _ in range(remainder):
                    mask, event = self._next(mask)
                    if event is not None:
                        raise AssertionError('terminal inside a checked orbit cycle')
                return mask, None
            if period == power:
                checkpoint, power, period = mask, power*2, 0
        return mask, None

    def run(self, mask, count):
        """Return (endpoint, (critical-word-offset,event) or None, edge work)."""
        if type(mask) is not int or mask < 0 or type(count) is not int or count < 0:
            raise ValueError('invalid terminal-orbit query')
        before = self.hits+self.computations
        path, positions, current, at = [], {}, mask, 0
        while at < count:
            node = self.nodes.get(current)
            if node is not None and node.route is not None:
                self._prefix(path, node.route)
                self.route_hits += 1
                out, terminal = node.route.result(count-at, self.nodes)
                terminal = None if terminal is None else (at+terminal[0], terminal[1])
                return out, terminal, self.hits+self.computations-before
            if current in positions:
                split = positions[current]
                join = self._cycle(path, split)
                self._prefix(path[:split], join)
                out = path[split+(count-split) % (len(path)-split)]
                return out, None, self.hits+self.computations-before
            if len(path) >= self.buffer_limit:
                out, terminal = self._brent(current, count-at)
                self._close_cached(mask)
                terminal = None if terminal is None else (at+terminal[0], terminal[1])
                return out, terminal, self.hits+self.computations-before
            positions[current] = len(path)
            path.append(current)
            following, event = self._next(current)
            if event is not None:
                self._prefix(path[:-1], self._terminal(current))
                return current, (at, event), self.hits+self.computations-before
            current, at = following, at+1
        self._close_cached(mask)
        return current, None, self.hits+self.computations-before

    def export(self):
        return (1, tuple((mask, node.following, int(node.event is not None))
                         for mask, node in sorted(self.nodes.items())),
                tuple(mask for mask, node in sorted(self.nodes.items()) if node.route is not None))

    def restore(self, data):
        """Recheck every edge against its original word and epoch signature."""
        if (not isinstance(data, tuple) or len(data) != 3 or data[0] != 1 or self.nodes or
                not isinstance(data[1], tuple) or not isinstance(data[2], tuple) or
                len(data[1]) > self.max_nodes):
            raise ValueError('invalid terminal-orbit snapshot')
        prepared = EpochGraph(self.transition, max_nodes=self.max_nodes,
                              buffer_limit=self.buffer_limit)
        previous = -1
        for item in data[1]:
            if (not isinstance(item, tuple) or len(item) != 3 or
                    any(type(v) is not int or v < 0 for v in item) or
                    item[0] <= previous or item[2] > 1):
                raise ValueError('invalid terminal-orbit edge')
            mask, following, terminal = item
            actual, event = self.transition(mask)
            if actual != following or (event is not None) != bool(terminal):
                raise ValueError('terminal-orbit edge differs from original word')
            size = 256+(mask.bit_length()+following.bit_length()+7)//8
            prepared._reserve(1, size)
            prepared.nodes[mask] = _Node(following, event)
            previous = mask
        closed = data[2]
        if (any(type(mask) is not int or mask not in prepared.nodes for mask in closed) or
                closed != tuple(sorted(set(closed)))):
            raise ValueError('invalid terminal-orbit closed set')
        allowed = set(closed)
        roots = set(closed)
        for mask in closed:
            node = prepared.nodes[mask]
            if node.event is None and node.following not in allowed:
                raise ValueError('an open terminal orbit was marked complete')
            if node.event is None:
                roots.discard(node.following)
        # Every prefix segment needs a root. Closing roots first uses the
        # minimum number of segments, so restoration never charges more than
        # the discovery order which originally admitted this closed set.
        for mask in sorted(roots):
            prepared._close_cached(mask, allowed)
        for mask in closed:
            if prepared.nodes[mask].route is None:
                prepared._close_cached(mask, allowed)
            if prepared.nodes[mask].route is None:
                raise ValueError('terminal-orbit closed routes exceed global budget')
        if self.ledger is not None and not self.ledger.reserve(len(prepared.nodes), prepared.bytes):
            raise ValueError('terminal-orbit snapshot exceeds global budget')
        self.nodes, self.bytes = prepared.nodes, prepared.bytes
        return self


def merge_snapshots(left, right):
    """Lossless declarative union; the owning Word rechecks it when loaded."""
    edges, closed = {}, set()
    for snapshot in (left, right):
        if not isinstance(snapshot, tuple) or len(snapshot) != 3 or snapshot[0] != 1:
            raise ValueError('invalid terminal-orbit snapshot version')
        for record in snapshot[1]:
            if (not isinstance(record, tuple) or len(record) != 3 or
                    any(type(v) is not int or v < 0 for v in record) or record[2] > 1):
                raise ValueError('invalid terminal-orbit edge')
            previous = edges.get(record[0])
            if previous is not None and previous != record:
                raise ValueError('conflicting terminal-orbit edge')
            edges[record[0]] = record
        for mask in snapshot[2]:
            if type(mask) is not int or mask < 0:
                raise ValueError('invalid terminal-orbit closed mask')
            closed.add(mask)
    if any(mask not in edges or not edges[mask][2] and edges[mask][1] not in closed for mask in closed):
        raise ValueError('open terminal orbit marked complete')
    return (1, tuple(edges[mask] for mask in sorted(edges)), tuple(sorted(closed)))
