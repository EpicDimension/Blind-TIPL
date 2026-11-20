"""Exact lazy L0-D0 with conditions; no decomposition or alternate PID syntax.

Facts describe the input of ONE pass.  Sparse rows are exact on that region.
Unknown implications stay unknown: a requested mask supplies a branch witness.
The snapshot consists exclusively of integers, tuples and None (wire version 1).
"""
from dataclasses import dataclass
from types import SimpleNamespace

from d0 import (np, Support, _Cycle, _CycleNode, _Node, _natural, _vector, _public,
                Evaluation)
from d0_hot import row_dot
from d0_small_power import (_INTEGER_BITS, NumericLimitExceeded,
                            check_matrix_size, check_state_bits)


def checked_identity(identity):
    """Validate stored guarded coordinates before constructing a flow."""
    if (type(identity) is not tuple or len(identity) != 3 or
            type(identity[0]) is not int or identity[0] != 1):
        raise ValueError('invalid guarded identity')
    version, width, program = identity
    if type(width) is not int or width <= 0 or type(program) is not tuple:
        raise ValueError('invalid guarded identity')
    if width > 5*len(program):
        raise ValueError('guarded word variables must fill its width')
    from components import _metadata
    try:
        return version, width, _metadata(program, 5, width)[0]
    except (TypeError, IndexError, OverflowError) as error:
        raise ValueError('invalid guarded identity') from error


def _public_matrix(matrix):
    if limit := _INTEGER_BITS.get():
        matrix._within_budget(limit)
    return _public(matrix.array)


def _minimal(masks):
    unique = set(masks)
    if len(unique) <= 1:
        return tuple(unique)
    if 0 in unique:
        return (0,)
    ordered = sorted(unique, key=lambda mask: (mask.bit_count(), mask))
    result = [ordered[0]]
    for mask in ordered[1:]:
        for old in result:
            if old & mask == old:
                break
        else:
            result.append(mask)
    return tuple(result)


@dataclass(frozen=True, slots=True)
class Facts:
    zeros: int = 0
    positive: tuple = ()
    negative: tuple = ()

    def refine(self, *, zeros=0, positive=(), negative=()):
        zeros |= self.zeros
        positive = self.positive + tuple(positive)
        negative = self.negative + tuple(negative)
        while True:
            remaining = ~zeros
            if positive:
                positive = _minimal(mask & remaining for mask in positive) if zeros else _minimal(positive)
                if not positive[0]:
                    return None
            if not negative:
                return Facts(zeros, positive)
            pairs, extra = set(), 0
            for left, right in negative:
                left, right = left & remaining, right & remaining
                if not left or not right:
                    continue
                extra |= left & right
                if left > right:
                    left, right = right, left
                for clause in positive:
                    if clause & left == clause:
                        extra |= right
                    if clause & right == clause:
                        extra |= left
                pairs.add((left, right))
            if not extra:
                return Facts(zeros, positive, tuple(sorted(pairs)))
            negative = pairs
            zeros |= extra

    def status(self, support):
        """Sound 0/1/None classifier, deliberately not an exact SAT oracle."""
        support &= ~self.zeros
        if not support:
            return 0
        if any(clause & support == clause for clause in self.positive):
            return 1
        return None

    def accepts(self, mask):
        return (not mask & self.zeros and
                all(mask & clause for clause in self.positive) and
                all(not mask & a or not mask & b for a, b in self.negative))


def _support(row):
    mask = 0
    for column, _ in row:
        mask |= 1 << column
    return mask


def _clean(rows, zeros):
    if not zeros:
        return rows
    cleaned = None
    for i, row in enumerate(rows):
        for j, (column, _) in enumerate(row):
            if zeros >> column & 1:
                if cleaned is None:
                    cleaned = list(rows)
                cleaned[i] = row[:j] + tuple(term for term in row[j+1:] if not zeros >> term[0] & 1)
                break
    return rows if cleaned is None else tuple(cleaned)


def _add(left, right):
    if not left:
        return right
    if not right:
        return left
    out, a, b = [], 0, 0
    limit = _INTEGER_BITS.get()
    while a < len(left) and b < len(right):
        i, x = left[a]
        j, y = right[b]
        if i <= j:
            value = x+y if i == j else x
            if limit and value.bit_length() > limit:
                raise NumericLimitExceeded()
            out.append((i, value))
            a += 1
        if j <= i:
            if j < i:
                out.append((j, y))
            b += 1
    out.extend(left[a:])
    out.extend(right[b:])
    return tuple(out)


def _move(rows, source, targets):
    amount = rows[source]
    out = list(rows)
    out[source] = ()
    for target in targets:
        out[target] = _add(out[target], amount)
    return tuple(out)


def _false_guard(supports, facts):
    if not all(supports):
        return True
    if len(supports) == 2:
        a, b = supports
        return any((a & left == a and b & right == b) or
                   (a & right == a and b & left == b)
                   for left, right in facts.negative)
    return False


def _enabled(mask, supports):
    return bool(mask & supports[0] and (len(supports) == 1 or mask & supports[1]))


def _leaf_successor(leaf, mask):
    if not leaf.supports:
        leaf.supports = tuple(map(_support, leaf.rows))
    following = 0
    for i, support in enumerate(leaf.supports):
        if mask & support:
            following |= 1 << i
    return following


class _State:
    __slots__ = ('pc', 'rows', 'facts', 'supports', 'children', '_matrix',
                 'certificate', '_dense_pass')

    def __init__(self, pc, rows, facts, supports=()):
        self.pc, self.rows, self.facts, self.supports = pc, rows, facts, supports
        self.children = [None, None] if supports else (None, None)
        self._matrix, self.certificate = None, None
        self._dense_pass = None


class Flow(Support):
    """Program-owned transition graph; numeric operators remain pool-owned."""

    def __init__(self, pool, program, width=None, identity=0, prefix=None):
        program = tuple(tuple(tuple(_natural(v, 'variable') for v in role)
                              for role in instruction) for instruction in program)
        if not program:
            raise ValueError('conditional program must be nonempty')
        for instruction in program:
            if (len(instruction) != 3 or len(instruction[0]) != 1 or
                    len(instruction[1]) > 2 or len(instruction[2]) > 2):
                raise ValueError('expected L0-D0 instruction')
            flat = sum(instruction, ())
            if len(flat) != len(set(flat)):
                raise ValueError('instruction roles must be disjoint')
        minimum = max(v for inst in program for role in inst for v in role)+1
        width = minimum if width is None else _natural(width, 'width')
        if width < minimum:
            raise ValueError('program exceeds width')
        self._init_word(pool, program, width, identity, prefix)

    @classmethod
    def _from_word(cls, pool, program, width, identity, prefix=None):
        """Reuse the immutable rows of a validated D0 word."""
        flow = cls.__new__(cls)
        flow._init_word(pool, program, width, identity, prefix)
        return flow

    def _init_word(self, pool, program, width, identity, prefix):
        super().__init__(pool, (), identity)
        self.width = width  # A conditional flow has no single Boolean matrix.
        self.program, self.root = program, None
        # Edges memoize new reductions. Keep aliases imported from snapshots.
        self._states, self._resolved, self._aliases, self.products = {}, {}, {}, {}
        self._entry_mask = None
        self._consumed = sum(1 << source for source in {s for (s,), _, _ in program})
        self.revision = 0
        written = {v for s, _, targets in program for v in s+targets}
        self.readonly = all(g not in written for _, guards, _ in program for g in guards)
        if not hasattr(pool, '_guard_rows'):
            pool._guard_rows = {}
        if not hasattr(pool, '_guard_facts'):
            pool._guard_facts = {}
        if prefix is not None:
            pc, rows = prefix
            self.root = self._state(pc, tuple(tuple(row) for row in rows), Facts())

    @property
    def compiler(self):
        return self

    @property
    def states(self):
        return self._states

    @property
    def resolved(self):
        return self._resolved

    def rebind(self, pool):
        self.pool = pool
        if not hasattr(pool, '_guard_rows'):
            pool._guard_rows = {}
        if not hasattr(pool, '_guard_facts'):
            pool._guard_facts = {}
        return self

    @property
    def object_identity(self):
        return 1, self.width, self.program

    def _rows(self, rows):
        return self.pool._guard_rows.setdefault(rows, rows)

    def _facts(self, facts):
        return self.pool._guard_facts.setdefault(facts, facts)

    def _state(self, pc, rows, facts):
        rows, facts = self._rows(rows), self._facts(facts)
        original = pc, rows, facts
        known = self._states.get(original)
        if known is None and self._aliases:
            known = self._aliases.get(original)
        if known is not None:
            return known
        rows = _clean(rows, facts.zeros)
        while pc < len(self.program):
            (source,), guards, targets = self.program[pc]
            if not rows[source]:
                pc += 1
                continue
            if not guards:
                rows = _move(rows, source, targets)
                pc += 1
                continue
            supports = tuple(_support(rows[g]) for g in guards)
            if _false_guard(supports, facts):
                pc += 1
            elif all(facts.status(a) == 1 for a in supports):
                rows = _move(rows, source, targets)
                pc += 1
            else:
                break
        else:
            supports = ()
        if rows is not original[1]:
            rows = self._rows(rows)
        key = original if pc == original[0] and rows is original[1] else (pc, rows, facts)
        known = None if key is original else self._states.get(key)
        if known is None:
            known = self._states[key] = _State(pc, rows, facts, supports)
            self.revision += 1
            if (journal := self.pool._journal) is not None:
                journal.flow(self, known.__sizeof__()+120)
        return known

    def resolve(self, mask):
        mask = self._mask(mask)
        known = self._resolved.get(mask)
        if known is not None:
            return known
        if self.root is None:
            self.root = self._state(0, tuple(((i, 1),) for i in range(self.width)), Facts())
        node = self.root
        while node.pc < len(self.program):
            outcome = _enabled(mask, node.supports)
            if node.children[outcome] is None:
                (source,), _, targets = self.program[node.pc]
                facts = (node.facts.refine(positive=node.supports) if outcome else
                         node.facts.refine(zeros=node.supports[0]) if len(node.supports) == 1 else
                         node.facts.refine(negative=(node.supports,)))
                if facts is None or not facts.accepts(mask):
                    raise AssertionError('requested branch lost its witness')
                rows = _move(node.rows, source, targets) if outcome else node.rows
                node.children[outcome] = self._state(node.pc+1, rows, facts)
                self.revision += 1
                if (journal := self.pool._journal) is not None:
                    journal.flow(self)
            node = node.children[outcome]
        self._resolved[mask] = node
        self.revision += 1
        if (journal := self.pool._journal) is not None:
            journal.flow(self, mask.__sizeof__()+32)
        return node

    def successor(self, mask):
        mask = self._mask(mask)
        node = self.nodes.get(mask)
        if node is not None:
            return node.successor
        return _leaf_successor(self.resolve(mask), mask)

    def _never_zero(self, variable):
        return not self._consumed & (1 << variable)

    def _stop_bound(self, mask, variable, *, future=True):
        """An exact first-pass zero, a global invariant, or the unknown sentinel."""
        if self.width > 256 or not 8 <= len(self.program) <= 128:
            return self
        readers = self._ancestors
        known = None if readers is None else readers.get(variable)
        if known is None:
            if not future:
                return self
            bit = 1 << variable
            lower = upper = bit
            for (source,), guards, targets in reversed(self.program):
                source = 1 << source
                target = sum(1 << v for v in targets)
                if not guards:
                    lower = (lower & ~source) | (source if lower & target else 0)
                    upper &= ~source
                else:
                    lower &= ~source
                if upper & target:
                    upper |= source
            known = upper, bool(lower & bit)
            if readers is None:
                readers = self._ancestors = {}
                if (journal := self.pool._journal) is not None:
                    journal.retained += 64
            readers[variable] = known
            if (journal := self.pool._journal) is not None:
                journal.retained += 88 + (upper.__sizeof__() if upper > 256 else 0)
        upper, invariant = known
        if invariant:
            return None
        return self if mask & upper else 1

    def _matrix_for(self, mask, leaf=None):
        if leaf is None:
            leaf = self.resolve(mask)
        if leaf._matrix is None:
            check_matrix_size(self.width)
            rows = [[0]*self.width for _ in range(self.width)]
            for i, row in enumerate(leaf.rows):
                for j, c in row:
                    rows[i][j] = c
            leaf._matrix = self.pool._matrix(rows)
            if self.width >= 17:
                leaf._matrix._prepare_permutation()
            self.revision += 1
            if (journal := self.pool._journal) is not None:
                journal.flow(self)
        return leaf._matrix

    def _numeric_leaf(self, mask):
        relevant = self._entry_mask
        if relevant is None:
            # Work backwards from every guard. A demanded destination reads
            # the source, which survives only when a guarded move can skip.
            relevant = 0
            for (source,), guards, targets in reversed(self.program):
                bit = 1 << source
                needed = relevant if guards else relevant & ~bit
                for target in targets:
                    if relevant & (1 << target):
                        needed |= bit
                        break
                for guard in guards:
                    needed |= 1 << guard
                relevant = needed
            self._entry_mask = relevant
        projected = mask & relevant
        leaf = self._resolved.get(projected)
        if leaf is None and projected != mask:
            # Snapshots may already contain a selection for the full mask.
            leaf = self._resolved.get(mask)
        return leaf if leaf is not None else self.resolve(projected)

    def _invariant(self, leaf):
        if leaf.certificate is not None:
            return bool(leaf.certificate)
        if self.readonly:
            leaf.certificate = 1
            self.revision += 1
            if (journal := self.pool._journal) is not None:
                journal.flow(self)
            return True
        facts = leaf.facts
        supports = leaf.supports or tuple(map(_support, leaf.rows))
        def pull(mask):
            out = 0
            while mask:
                bit = mask & -mask
                out |= supports[bit.bit_length()-1]
                mask ^= bit
            return out
        good = (facts.status(pull(facts.zeros)) == 0 and
                all(facts.status(pull(p)) == 1 for p in facts.positive) and
                all(_false_guard((pull(a), pull(b)), facts) for a, b in facts.negative))
        leaf.certificate = int(good)
        self.revision += 1
        if (journal := self.pool._journal) is not None:
            journal.flow(self)
        return good

    def product(self, mask, count):
        """Ordered product for a finite discovered path segment."""
        mask, count = self._mask(mask), _natural(count, 'count')
        key = mask, count
        if not count:
            return self.pool._identity(self.width)
        known = self.products.get(key)
        if known is not None:
            return known
        if count >= 16:
            node = self.nodes[mask]
            states = node.cycle.states
            if not node.distance and 64 <= len(states) and count <= len(states):
                try:
                    return self._cycle_product(states, node.phase, count)
                except NumericLimitExceeded:
                    # Grouping can expose a large intermediate that the
                    # original suffix order would eliminate before retaining.
                    pass
        return self._suffix_product(mask, count)

    def _cycle_product(self, states, phase, count):
        start = states[phase]
        key = start, count
        known = self.products.get(key)
        if known is not None:
            return known
        if count == 1:
            return self._matrix_for(start)
        period = len(states)
        if count > period-phase:
            left = period-phase
        else:
            # Split at the largest aligned boundary strictly inside the span.
            edge = 1 << ((phase ^ (phase+count-1)).bit_length()-1)
            left = edge - (phase & (edge-1))
        first = self._cycle_product(states, phase, left)
        last = self._cycle_product(states, (phase+left) % period, count-left)
        result = last.product(first)
        self.products[key] = result
        if (journal := self.pool._journal) is not None:
            journal.flow(self, 88)
        return result

    def _suffix_product(self, mask, count):
        path, current, remaining = [], mask, count
        while remaining and (current, remaining) not in self.products:
            path.append((current, remaining))
            current = self.nodes[current].successor
            remaining -= 1
        result = self.pool._identity(self.width) if not remaining else self.products[current, remaining]
        for current, remaining in reversed(path):
            matrix = self._matrix_for(current)
            result = matrix if remaining == 1 else result.product(matrix)
            self.products[current, remaining] = result
            if (journal := self.pool._journal) is not None:
                journal.flow(self, 88)
        return result

    def chunks(self, mask, steps):
        if not steps:
            return ()
        leaf = self.resolve(mask)
        if self._invariant(leaf):
            return ((self._matrix_for(mask, leaf), steps),)
        return self._cycle_chunks(mask, steps)

    def _cycle_chunks(self, mask, steps):
        node, chunks = self._populate(mask), []
        count = min(steps, node.distance)
        if count:
            chunks.append((self.product(mask, count), 1))
            steps -= count
        if not steps:
            return tuple(chunks)
        cycle, phase = node.cycle.states, node.phase
        if phase:
            count = min(steps, len(cycle)-phase)
            chunks.append((self.product(cycle[phase], count), 1))
            steps -= count
        turns, rest = divmod(steps, len(cycle))
        if turns:
            chunks.append((self.product(cycle[0], len(cycle)), turns))
        if rest:
            chunks.append((self.product(cycle[0], rest), 1))
        return tuple(chunks)

    def stats(self):
        return dict(states=len(self._states), aliases=len(self._aliases),
                    resolved=len(self._resolved), nodes=len(self.nodes),
                    products=len(self.products),
                    materialized=sum(s._matrix is not None for s in self._states.values()))

    def snapshot(self, encode_matrix, *, fact_values=None):
        rows, facts, row_ids, fact_ids = [], [], {}, {}
        def row_id(value):
            if value not in row_ids:
                row_ids[value] = len(rows)
                rows.append(value)
            return row_ids[value]
        def fact_id(value):
            if value not in fact_ids:
                fact_ids[value] = len(facts)
                facts.append((value.zeros, value.positive, value.negative))
                if fact_values is not None:
                    fact_values.append(value)
            return fact_ids[value]
        states = tuple(self._states.values())
        ids = {id(state): i for i, state in enumerate(states)}
        table = tuple((s.pc, row_id(s.rows), fact_id(s.facts),
                       None if s.children[0] is None else ids[id(s.children[0])],
                       None if s.children[1] is None else ids[id(s.children[1])],
                       None if s._matrix is None else encode_matrix(s._matrix),
                       s.certificate) for s in states)
        aliases = tuple(sorted((pc, row_id(r), fact_id(f), ids[id(target)])
                               for (pc, r, f), target in self._aliases.items()))
        cycles = tuple(dict.fromkeys(n.cycle.states for n in self.nodes.values()))
        cycle_ids = {value: i for i, value in enumerate(cycles)}
        return (1, None if self.root is None else ids[id(self.root)], tuple(rows), tuple(facts), table,
                tuple((m, ids[id(s)]) for m, s in sorted(self._resolved.items())), cycles,
                tuple((m, n.successor, n.distance, cycle_ids[n.cycle.states], n.phase)
                      for m, n in sorted(self.nodes.items())),
                tuple((m, v, answer) for (m, v), answer in sorted(self.zeros.items())),
                tuple((m, count, encode_matrix(matrix)) for (m, count), matrix in sorted(self.products.items())),
                aliases)

    @classmethod
    def restore(cls, pool, identity, snapshot, decode_matrix, row_atoms=None, *, image_tables=None,
                _checked_identity=False):
        try:
            return cls._restore(pool, identity, snapshot, decode_matrix, row_atoms, image_tables,
                                _checked_identity)
        except (TypeError, IndexError, KeyError, OverflowError) as error:
            raise ValueError('malformed guarded cache snapshot') from error

    @classmethod
    def _restore(cls, pool, identity, snapshot, decode_matrix, row_atoms, image_tables, checked):
        if not isinstance(identity, tuple) or len(identity) != 3 or identity[0] != 1:
            raise ValueError('invalid guarded identity')
        if not isinstance(snapshot, tuple) or len(snapshot) != 11 or snapshot[0] != 1:
            raise ValueError('invalid guarded snapshot version')
        _, width, program = identity
        flow = cls._from_word(pool, program, width, 0) if checked else cls(pool, program, width)
        _, root, rows, raw_facts, states, resolved, cycles, nodes, zeros, products, aliases = snapshot
        def integer(v, label='snapshot integer'):
            if type(v) is not int or v < 0:
                raise ValueError('invalid '+label)
            return v
        def mask(v):
            integer(v, 'mask')
            return flow._mask(v)
        def reference(values, i):
            integer(i, 'reference')
            if i >= len(values):
                raise ValueError('guarded reference outside table')
            return values[i]
        row_values = []
        row_atoms = {} if row_atoms is None else row_atoms
        for value in rows:
            if not isinstance(value, tuple) or len(value) != flow.width:
                raise ValueError('invalid sparse matrix width')
            for row in value:
                previous = -1
                for j, c in row:
                    if integer(j) <= previous or j >= flow.width or not integer(c):
                        raise ValueError('invalid sparse matrix entry')
                    previous = j
            value = tuple(row_atoms.setdefault(row, row) for row in value)
            row_values.append(flow._rows(value))
        facts_values = []
        for z, p, n in raw_facts:
            mask(z)
            for a in p:
                mask(a)
            for a, b in n:
                mask(a)
                mask(b)
            value = Facts(z, p, n)
            if value.refine() != value:
                raise ValueError('invalid or noncanonical guarded facts')
            facts_values.append(flow._facts(value))
        state_values = []
        for record in states:
            if len(record) != 7:
                raise ValueError('invalid guarded state')
            pc, rid, fid, no, yes, mid, cert = record
            if (integer(pc) > len(flow.program) or
                    cert is not None and (type(cert) is not int or cert not in (0, 1))):
                raise ValueError('invalid guarded state position/certificate')
            r, f = reference(row_values, rid), reference(facts_values, fid)
            if f.zeros and any(f.zeros & (1 << j) for row in r for j, _ in row):
                raise ValueError('unclean guarded rows')
            supports = () if pc == len(flow.program) else tuple(_support(r[g]) for g in flow.program[pc][1])
            s = _State(pc, r, f, supports)
            if pc < len(flow.program) and (not supports or cert is not None or mid is not None):
                raise ValueError('invalid guarded branch payload')
            if pc == len(flow.program) and (no is not None or yes is not None):
                raise ValueError('leaf has children')
            if mid is not None:
                s._matrix = decode_matrix(integer(mid, 'matrix id'))
                if s._matrix.size != flow.width:
                    raise ValueError('guarded leaf matrix mismatch')
                if (np.count_nonzero(s._matrix.array) != sum(map(len, r)) or
                        any(int(s._matrix.array[i, j]) != coefficient
                            for i, row in enumerate(r) for j, coefficient in row)):
                    raise ValueError('guarded leaf matrix mismatch')
                if flow.width >= 17:
                    s._matrix._prepare_permutation()
            s.certificate = cert
            key = pc, r, f
            if key in flow._states:
                raise ValueError('duplicate guarded state')
            flow._states[key] = s
            state_values.append(s)
        for s, record in zip(state_values, states):
            for outcome, target in enumerate(record[3:5]):
                if target is not None:
                    child = reference(state_values, target)
                    if child.pc <= s.pc:
                        raise ValueError('guarded decision graph is cyclic')
                    s.children[outcome] = child
        flow.root = None if root is None else reference(state_values, root)
        if flow.root is None and any((rows, raw_facts, states, aliases, resolved,
                                      cycles, nodes, products)):
            raise ValueError('guarded compiler data without root')
        for m, target in resolved:
            m, s = mask(m), reference(state_values, target)
            if m in flow._resolved or s.pc != len(flow.program) or not s.facts.accepts(m):
                raise ValueError('invalid resolved guarded mask')
            flow._resolved[m] = s
        for pc, rid, fid, target in aliases:
            if integer(pc) > len(flow.program):
                raise ValueError('invalid alias position')
            key = pc, reference(row_values, rid), reference(facts_values, fid)
            s = reference(state_values, target)
            if key in flow._aliases or pc > s.pc or key[2] != s.facts:
                raise ValueError('invalid guarded alias')
            flow._aliases[key] = s
        flow._verify_compiler(state_values)
        flow._restore_graph(cycles, nodes, mask, integer)
        consumed = {source for (source,), _, _ in flow.program} if zeros else ()
        for m, v, answer in zeros:
            key = mask(m), integer(v)
            answer = None if answer is None else integer(answer)
            if (v >= flow.width or key in flow.zeros or
                    ((answer == 0) != (not bool(m & (1 << v)))) or
                    answer is not None and answer.bit_length() > flow.width or
                    answer != 0 and m not in flow.nodes and
                    not (answer is None and v not in consumed)):
                raise ValueError('invalid guarded zero cache')
            flow.zeros[key] = answer
        for (m, variable), answer in flow.zeros.items():
            bit = 1 << variable
            if not m & bit:
                continue
            if answer is None and variable not in consumed:
                continue
            successor = flow.nodes[m].successor
            if not successor & bit:
                if answer != 1:
                    raise ValueError('inconsistent immediate guarded first zero')
            else:
                key = successor, variable
                if key not in flow.zeros:
                    raise ValueError('incomplete guarded first-zero suffix')
                following = flow.zeros[key]
                if ((answer is None) != (following is None) or
                        answer is not None and answer != following+1):
                    raise ValueError('inconsistent guarded first-zero time')
        for m, count, mid in products:
            key = mask(m), integer(count)
            matrix = decode_matrix(integer(mid))
            if m not in flow.nodes or not count or key in flow.products or matrix.size != flow.width:
                raise ValueError('invalid guarded product')
            flow.products[key] = matrix
        if image_tables is not None:
            image_tables.extend((tuple(row_values), tuple(facts_values)))
        flow.revision = 0
        return flow

    def _verify_compiler(self, states):
        """Replay symbolic compiler claims without trusting its loaded memo tables."""
        if self.root is None:
            return
        check = Flow(SimpleNamespace(_journal=None), self.program, self.width)
        def same(left, right):
            return (left.pc == right.pc and left.rows == right.rows and
                    left.facts == right.facts)
        identity = tuple(((i, 1),) for i in range(self.width))
        if not same(self.root, check._state(0, identity, Facts())):
            raise ValueError('guarded root differs from canonical program input')
        seen, pending = set(), [self.root]
        while pending:
            state = pending.pop()
            if state in seen:
                continue
            seen.add(state)
            for outcome, child in enumerate(state.children):
                if child is None:
                    continue
                (source,), _, targets = self.program[state.pc]
                facts = (state.facts.refine(positive=state.supports) if outcome else
                         state.facts.refine(zeros=state.supports[0]) if len(state.supports) == 1 else
                         state.facts.refine(negative=(state.supports,)))
                if facts is None:
                    raise ValueError('contradictory guarded branch has a child')
                rows = _move(state.rows, source, targets) if outcome else state.rows
                if not same(child, check._state(state.pc+1, rows, facts)):
                    raise ValueError('guarded child differs from symbolic branch replay')
                pending.append(child)
            if state.certificate == 1:
                leaf = check._state(state.pc, state.rows, state.facts)
                if not check._invariant(leaf):
                    raise ValueError('false guarded invariance certificate')
        if len(seen) != len(states):
            raise ValueError('unreachable guarded compiler state')
        for (pc, rows, facts), target in self._aliases.items():
            if not same(target, check._state(pc, rows, facts)):
                raise ValueError('guarded alias differs from symbolic replay')
        for mask, expected in self._resolved.items():
            state = self.root
            while state.pc < len(self.program):
                outcome = _enabled(mask, state.supports)
                state = state.children[outcome]
                if state is None:
                    raise ValueError('resolved guarded mask crosses an open branch')
            if state is not expected:
                raise ValueError('resolved guarded mask points to a different leaf')

    def _restore_graph(self, cycles, records, mask, integer):
        cycle_values, used = [], set()
        for raw in cycles:
            if not raw or min(raw) != raw[0] or len(set(raw)) != len(raw):
                raise ValueError('invalid guarded cycle')
            for m in raw:
                mask(m)
                if m in used:
                    raise ValueError('overlapping guarded cycles')
                used.add(m)
            cycle_values.append(_Cycle(raw))
        data = {}
        for m, successor, distance, cid, phase in records:
            mask(m)
            mask(successor)
            integer(distance)
            integer(cid)
            integer(phase)
            if m in data or cid >= len(cycle_values) or phase >= len(cycle_values[cid].states):
                raise ValueError('invalid guarded graph node')
            if m not in self._resolved:
                raise ValueError('graph node has no resolved leaf')
            data[m] = successor, distance, cid, phase
        for m, (successor, distance, cid, phase) in data.items():
            expected = _leaf_successor(self._resolved[m], m)
            if successor != expected:
                raise ValueError('guarded successor differs from resolved rows')
            if successor not in data:
                raise ValueError('missing guarded successor')
            cycle = cycle_values[cid]
            if not distance:
                if m != cycle.states[phase] or successor != cycle.states[(phase+1) % len(cycle.states)]:
                    raise ValueError('invalid guarded cycle edge')
                self.nodes[m] = _CycleNode(successor, cycle, phase)
            elif data[successor][1:] != (distance-1, cid, phase):
                raise ValueError('invalid guarded prefix edge')
        if any(m not in self.nodes for m in used):
            raise ValueError('missing guarded cycle member')
        for m in sorted(data, key=lambda m: data[m][1], reverse=True):
            if m in self.nodes:
                continue
            path, current = [], m
            while current not in self.nodes:
                path.append(current)
                current = data[current][0]
            segment, join = tuple(path), self.nodes[current]
            for offset in reversed(range(len(path))):
                v = path[offset]
                successor, distance, cid, phase = data[v]
                self.nodes[v] = _Node(successor, distance, cycle_values[cid], phase, segment, offset, join)


class GuardedUniverse:
    __slots__ = ('program', 'trajectory')

    def __init__(self, program, mask):
        self.program, self.trajectory = program, program.trajectory(mask)

    @property
    def initial_matrix(self):
        return _public_matrix(self.program.flow.product(self.trajectory.start, len(self.trajectory.prefix)))

    @property
    def cycle_matrix(self):
        t = self.trajectory
        return _public_matrix(self.program.flow.product(t.cycle[t.phase], len(t.cycle)))


class GuardedD0:
    __slots__ = ('pool', 'flow', 'support', 'width', 'active', 'pid', '_finite')

    def __init__(self, pool, flow, pid=None):
        self.pool, self.flow, self.support = pool, flow, flow
        self.width, self.active, self.pid = flow.width, tuple(range(flow.width)), pid
        self._finite = None

    def finite_plan(self):
        if self._finite is None:
            from components import remember_flat
            from finite_d0 import get_plan
            word = remember_flat(self.pool, self.flow.program, self.width, self)
            self._finite = get_plan(word) or False
        return self._finite or None

    def supply_finite(self, variable):
        from components import remember_flat
        return remember_flat(self.pool, self.flow.program, self.width, self).supply_finite(variable)

    def last_supply(self, mask, variable):
        from components import remember_flat
        return remember_flat(self.pool, self.flow.program, self.width, self).last_supply(mask, variable)

    @property
    def kernel(self):
        raise ValueError('conditional program requires a mask: use matrix_for')

    @property
    def matrix(self):
        raise ValueError('conditional program requires matrix_for(mask)')

    def power(self, steps):
        raise ValueError('conditional program requires power_for(mask, steps)')

    @property
    def support_id(self):
        return 'guard', self.flow.identity

    def matrix_for(self, mask):
        return _public_matrix(self.flow._matrix_for(mask))

    def power_for(self, mask, steps):
        mask, steps = self.flow._mask(mask), _natural(steps, 'steps')
        if not steps:
            check_matrix_size(self.width)
            return _public(self.pool._identity(self.width).array)
        leaf = self.flow.resolve(mask)
        if self.flow._invariant(leaf):
            return _public(self.flow._matrix_for(mask, leaf).power(steps).array)
        finite = self.finite_plan()
        if finite is not None:
            return _public_matrix(finite.power(mask, steps))
        key = mask, steps
        known = self.flow.products.get(key)
        if known is not None:
            return _public_matrix(known)
        result = None
        for matrix, count in self.flow._cycle_chunks(mask, steps):
            matrix = matrix.power(count) if count != 1 else matrix
            result = matrix if result is None else matrix.product(result)
        # A single cycle chunk may already have recorded this exact product.
        if (journal := self.pool._journal) is not None and key not in self.flow.products:
            journal.flow(self.flow, 88)
        self.flow.products[key] = result
        return _public_matrix(result)

    def trajectory(self, mask):
        return self.flow.trajectory(mask)

    def universe(self, mask):
        return GuardedUniverse(self, mask)

    def mask_after(self, mask, steps):
        finite = self.finite_plan()
        if finite is not None:
            return finite.mask_after(mask, steps)
        return self.trajectory(mask).mask_after(steps)

    def first_zero(self, mask, variable):
        if self._finite is False:
            return self.flow.first_zero(mask, variable)
        finite = self.finite_plan()
        if finite is not None:
            return finite.first_zero(mask, variable)
        return self.flow.first_zero(mask, variable)

    def apply(self, values, steps=1):
        values, steps = _vector(values, self.width), _natural(steps, 'steps')
        if not steps:
            return values
        return check_state_bits(self._apply(values, steps))

    def _apply(self, values, steps, mask=None):
        if not steps:
            return values
        if mask is None:
            mask = 0
            for i, value in enumerate(values):
                if value:
                    mask |= 1 << i
        if not mask:
            self.flow._populate(mask)
            return values
        if steps == 1:
            leaf = self.flow._numeric_leaf(mask)
            matrix = leaf._matrix
            if matrix is not None:
                return matrix.dot(values)
            if leaf._dense_pass:
                return self.flow._matrix_for(mask, leaf).dot(values)
            if leaf._dense_pass is None:
                # Keep the first pass sparse. A second pass pays for a dense
                # matrix only when enough coefficients can use its fast dot.
                width = self.width
                leaf._dense_pass = width >= 8 and sum(map(len, leaf.rows)) >= width*max(3, width//4)
            self.pool._stats['matrix_vectors'] += 1
            return tuple(row_dot(row, values) for row in leaf.rows)
        finite = self._finite
        if finite and (mask in finite.prefixes or mask in finite.fusions):
            return finite._apply(values, steps, mask)
        leaf = self.flow._numeric_leaf(mask)
        if self.flow._invariant(leaf):
            return self.flow._matrix_for(mask, leaf).apply(values, steps)
        finite = self.finite_plan()
        if finite is not None:
            return finite._apply(values, steps, mask)
        for matrix, count in self.flow._cycle_chunks(mask, steps):
            values = matrix.dot(values) if count == 1 else matrix.apply(values, count)
        return values

    def _evaluate_one_pass(self, values, variable):
        if not values[variable]:
            return Evaluation(values, 0, 0, True)
        mask = sum(1 << i for i, v in enumerate(values) if v)
        output = check_state_bits(self._apply(values, 1, mask))
        if not output[variable]:
            return Evaluation(output, 1, 1, True)
        first = None if self.flow._never_zero(variable) else self.first_zero(mask, variable)
        return Evaluation(output, 1, first, False)

    def evaluate(self, values, steps=1, *, stop_variable=None):
        values, steps = _vector(values, self.width), _natural(steps, 'steps')
        if steps == 1 and stop_variable is not None:
            variable = _natural(stop_variable, 'variable')
            if variable >= self.width:
                raise ValueError('variable outside matrix')
            return self._evaluate_one_pass(values, variable)
        mask = None if stop_variable is None else sum(1 << i for i, v in enumerate(values) if v)
        first = None if stop_variable is None else self.first_zero(mask, stop_variable)
        actual = steps if first is None else min(steps, first)
        output = check_state_bits(self._apply(values, actual, mask)) if actual else values
        return Evaluation(output, actual, first,
                          stop_variable is not None and first is not None and first <= steps)


def merge_snapshots(left, right):
    """Union compatible wire knowledge; matrix IDs must name one object store."""
    if left[0] != 1 or right[0] != 1 or len(left) != 11 or len(right) != 11:
        raise ValueError('incompatible guarded snapshots')
    rows, facts, states, row_index, fact_index, state_index = [], [], [], {}, {}, {}
    def intern(value, table, index):
        if value not in index:
            index[value] = len(table)
            table.append(value)
        return index[value]
    maps = []
    for snap in (left, right):
        rm = [intern(r, rows, row_index) for r in snap[2]]
        fm = [intern(f, facts, fact_index) for f in snap[3]]
        sm = []
        for pc, r, f, _, _, _, _ in snap[4]:
            key = pc, rm[r], fm[f]
            if key not in state_index:
                state_index[key] = len(states)
                states.append([pc, rm[r], fm[f], None, None, None, None])
            sm.append(state_index[key])
        maps.append((rm, fm, sm))
    roots, resolved, cycles, cycle_index, nodes, zeros, products, aliases = [], {}, [], {}, {}, {}, {}, {}
    def assign(table, key, value):
        if key in table and table[key] != value:
            raise ValueError('conflicting guarded cache knowledge')
        table[key] = value
    for snap, (rm, fm, sm) in zip((left, right), maps):
        if snap[1] is not None:
            roots.append(sm[snap[1]])
        for i, raw in enumerate(snap[4]):
            target = states[sm[i]]
            for pos in (3, 4, 5):
                value = raw[pos]
                if value is not None:
                    value = sm[value] if pos < 5 else value
                    if target[pos] is not None and target[pos] != value:
                        raise ValueError('conflicting guarded state knowledge')
                    target[pos] = value
            if raw[6] is not None:
                target[6] = max(target[6] or 0, raw[6])
        for m, s in snap[5]:
            assign(resolved, m, sm[s])
        cm = [intern(c, cycles, cycle_index) for c in snap[6]]
        for m, successor, distance, cid, phase in snap[7]:
            assign(nodes, m, (successor, distance, cm[cid], phase))
        for m, v, answer in snap[8]:
            assign(zeros, (m, v), answer)
        for m, count, mid in snap[9]:
            assign(products, (m, count), mid)
        for pc, r, f, s in snap[10]:
            assign(aliases, (pc, rm[r], fm[f]), sm[s])
    if roots and any(root != roots[0] for root in roots):
        raise ValueError('conflicting guarded roots')
    return (1, roots[0] if roots else None, tuple(rows), tuple(facts), tuple(map(tuple, states)),
            tuple(sorted(resolved.items())), tuple(cycles),
            tuple((m, *value) for m, value in sorted(nodes.items())),
            tuple((m, v, answer) for (m, v), answer in sorted(zeros.items())),
            tuple((m, count, mid) for (m, count), mid in sorted(products.items())),
            tuple((pc, r, f, target) for (pc, r, f), target in sorted(aliases.items())))


__all__ = ['Facts', 'Flow', 'GuardedD0', 'GuardedUniverse', 'merge_snapshots']
