"""Exact L0-D0, with pool-local content and support sharing.

No component decomposition. Only globally zero rows AND columns are removed.
The Boolean graph is lazy; numeric powers belong to matrices, not masks/PIDs.
"""
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import chain
from operator import index
from math import gcd
from sys import modules
from types import MappingProxyType

import numpy as np

from d0_binary import Reader, matrix_pack, matrix_unpack
from d0_small_power import (_AGGREGATE_BITS, _INTEGER_BITS, MATRIX_CELLS, NumericLimitExceeded,
                            bounded_binomial, bounded_product, check_integer_bits,
                            check_integer_row, check_state_bits,
                            check_matrix_bits, check_matrix_size, check_product_bits,
                            Binomial as _Binomial,
                            weighted_functional_power as _functional_power,
                            scalar_power as _scalar_power, selected as _small_power_selected,
                            fibonacci_coefficients as _fibonacci_coefficients,
                            cubic_convolution as _cubic_convolution,
                            jordan3_coefficients as _jordan3_coefficients,
                            optional_mpz as _optional_mpz,
                            share_legacy as _share_legacy,
                            track_legacy_candidate as _track_legacy_candidate,
                            _learn_ladder)
from pid import Limits, _decode_flat, _flat, _integer, _materialized_events


_EMPTY_MATRIX_CACHE = MappingProxyType({})
_MPZ_ARRAY = None


def clear_matrix_backend_cache():
    """Release the lazily created GMP array converter."""
    global _MPZ_ARRAY
    _MPZ_ARRAY = None


def _dtype(maximum):
    if maximum <= 255:
        return np.uint8
    if maximum <= 65535:
        return np.uint16
    if maximum <= (1 << 32)-1:
        return np.uint32
    if maximum <= (1 << 64)-1:
        return np.uint64
    return object


def _large_matmul(left, right, minimum_bits=1024):
    # Conversion pays when large integers participate throughout the product.
    # In particular, a single large coefficient must not trigger it.
    global _MPZ_ARRAY
    if (_MPZ_ARRAY is not False and
            sum(v.bit_length() >= minimum_bits for v in left.flat)*2 >= left.size and
            sum(v.bit_length() >= minimum_bits for v in right.flat)*2 >= right.size):
        if _MPZ_ARRAY is None:
            mpz = _optional_mpz()
            _MPZ_ARRAY = np.frompyfunc(mpz, 1, 1) if mpz else False
        if _MPZ_ARRAY is not False:
            return _MPZ_ARRAY(left) @ _MPZ_ARRAY(right)
    return left @ right


def _gather_product(left, right):
    zero = (0,)*left.size
    rows = []
    for source in left.scalar_rows:
        if source:
            k, coefficient = source[0]
            following = right.scalar_rows[k]
            if following:
                j, value = following[0]
                rows.append(zero[:j]+(coefficient*value,)+zero[j+1:])
                continue
        rows.append(zero)
    return tuple(rows)


def _nonzero_rows(array):
    rows = [[] for _ in range(len(array))]
    i, j = array.nonzero()
    for row, col, coefficient in zip(i.tolist(), j.tolist(), array[i, j].tolist()):
        rows[row].append((col, int(coefficient)))
    return rows


def _sparse_product(left, right):
    n = left.size
    for kernel in (left, right):
        reader = Reader(kernel.blob)
        reader.u()
        if reader.u() != 8 or reader.u() > n*n//16:
            return None

    a, b = _nonzero_rows(left.array), _nonzero_rows(right.array)
    # Concentrated inputs can still generate many products at low density.
    if sum(len(b[k]) for row in a for k, _ in row) > n*n:
        return None
    rows = []
    for row in a:
        dest = [0]*n
        for k, coefficient in row:
            for j, value in b[k]:
                dest[j] += coefficient*value
        rows.append(tuple(dest))
    return tuple(rows)


def _natural(value, label="value"):
    if type(value) is int:
        if value < 0:
            raise ValueError(label + " must be nonnegative")
        return value
    if isinstance(value, (bool, np.bool_)):
        raise TypeError(label + " must be an integer")
    value = index(value)
    if value < 0:
        raise ValueError(label + " must be nonnegative")
    return value


def _vector(values, width):
    if type(values) is tuple:
        for v in values:
            if type(v) is not int or v < 0:
                values = tuple(_natural(value) for value in values)
                break
    else:
        values = tuple(_natural(v) for v in values)
    if len(values) != width:
        raise ValueError("wrong input width")
    return check_state_bits(values)


def _freeze(rows, blob=None):
    n = len(rows)
    maximum = int(max(map(max, rows), default=0))
    if blob is not None:
        position = max(1, (n.bit_length()+6)//7)
        code = blob[position]
        if 3 <= code <= 6:
            array = np.frombuffer(blob, dtype="<u"+str(1 << (code-3)), offset=position+1).reshape((n, n))
            return array, maximum
    if n <= 16 and maximum <= 255:
        data = bytes(chain.from_iterable(rows))
        return np.frombuffer(data, dtype=np.uint8).reshape((n, n)), maximum
    array = np.asarray(rows, dtype=_dtype(maximum)).reshape((n, n))
    if array.dtype == object:
        array.flags.writeable = False
    else:
        array = np.frombuffer(array.tobytes(), dtype=array.dtype).reshape((n, n))
    return array, maximum


def _public(array):
    if array.dtype == object:
        array = array.copy()
        array.flags.writeable = False
    else:
        array = array.view()
    return array


def _column_masks(matrix):
    n = matrix.size
    if n <= 2:
        columns = [0]*n
        for k, value in enumerate(matrix.small):
            if value:
                i, j = divmod(k, n)
                columns[j] |= 1 << i
        return tuple(columns)
    if matrix.scalar_rows is not None:
        columns = [0]*n
        for i, row in enumerate(matrix.scalar_rows):
            bit = 1 << i
            for j, _ in row:
                columns[j] |= bit
        return tuple(columns)
    packed = np.packbits(matrix.array.T != 0, axis=1, bitorder="little")
    return tuple(int.from_bytes(row, "little") for row in packed)


def _next_support(columns, mask):
    following = 0
    while mask:
        low = mask & -mask
        following |= columns[low.bit_length()-1]
        mask ^= low
    return following


@dataclass(frozen=True, slots=True)
class _Cycle:
    states: tuple


class _CycleZeros:
    """Derived only from an existing cycle; no partial proof chain on disk."""
    __slots__ = ('primary', 'rows', 'others', 'mask', 'observer', 'date')

    def __init__(self, cycle):
        self.primary = cycle
        self.rows = {}
        self.others = None
        self.mask = self.observer = self.date = None


@dataclass(frozen=True, slots=True)
class _CycleNode:
    successor: int
    cycle: _Cycle
    phase: int
    distance = 0
    segment = ()
    offset = 0
    join = None


@dataclass(frozen=True, slots=True)
class _Node:
    successor: int
    distance: int
    cycle: _Cycle
    phase: int
    segment: tuple
    offset: int
    join: object


class _Masks(Sequence):
    """An indexed suffix view over shared path segments and a shared cycle."""
    __slots__ = ("node", "length")

    def __init__(self, node, length):
        self.node, self.length = node, length

    def __len__(self):
        return self.length

    def __getitem__(self, position):
        if isinstance(position, slice):
            return tuple(self)[position]
        position = index(position)
        if position < 0:
            position += self.length
        if not 0 <= position < self.length:
            raise IndexError(position)
        node = self.node
        if position >= node.distance:
            return node.cycle.states[(node.phase + position-node.distance) % len(node.cycle.states)]
        while position >= len(node.segment)-node.offset:
            position -= len(node.segment)-node.offset
            node = node.join
        return node.segment[node.offset+position]

    def __iter__(self):
        node, left = self.node, min(self.length, self.node.distance)
        while left:
            amount = min(left, len(node.segment)-node.offset)
            for i in range(node.offset, node.offset+amount):
                yield node.segment[i]
            left -= amount
            node = node.join
        for i in range(max(0, self.length-self.node.distance)):
            yield self.node.cycle.states[(self.node.phase+i) % len(self.node.cycle.states)]


class Trajectory:
    __slots__ = ("_support", "start", "_node", "states", "prefix", "cycle", "phase")

    def __init__(self, support, start):
        self._support, self.start = support, start
        self._node = node = support.nodes[start]
        self.prefix = _Masks(node, node.distance)
        self.states = _Masks(node, node.distance+len(node.cycle.states))
        self.cycle, self.phase = node.cycle.states, node.phase

    def mask_after(self, steps):
        steps = _natural(steps, "steps")
        node = self._node
        if steps < node.distance:
            return self.states[steps]
        cycle = self.cycle
        return cycle[0] if len(cycle) == 1 else cycle[(self.phase+steps-node.distance) % len(cycle)]


class Support:
    __slots__ = ("pool", "columns", "width", "identity", "nodes", "zeros", "_ancestors",
                 "_cycle_zeros")

    def __init__(self, pool, columns, identity):
        self.pool, self.columns, self.width = pool, columns, len(columns)
        self.identity, self.nodes, self.zeros = identity, {}, {}
        self._ancestors = self._cycle_zeros = None

    def _mask(self, mask):
        mask = _natural(mask, "mask")
        if mask.bit_length() > self.width:
            raise ValueError("mask outside matrix")
        return mask

    def successor(self, mask):
        mask = self._mask(mask)
        node = self.nodes.get(mask)
        if node is not None:
            return node.successor
        return _next_support(self.columns, mask)

    def trajectory(self, mask):
        mask = self._mask(mask)
        self._populate(mask)
        return Trajectory(self, mask)

    def _populate(self, mask):
        """Internal masks are already checked; hot numeric calls need no views."""
        nodes = self.nodes
        node = nodes.get(mask)
        if node is not None:
            self.pool._stats["trajectory_hits"] += 1
            return node
        path, positions, state = [], {}, mask
        successor = self.successor
        while state not in nodes and state not in positions:
            positions[state] = len(path)
            path.append(state)
            state = successor(state)
        self.pool._stats["successor_computations"] += len(path)
        split = positions.get(state)
        new_cycle = None
        if split is not None:
            raw_cycle = tuple(path[split:])
            rotation = raw_cycle.index(min(raw_cycle))
            cycle = new_cycle = _Cycle(raw_cycle[rotation:]+raw_cycle[:rotation])
            for phase, current in enumerate(cycle.states):
                following = cycle.states[(phase+1) % len(cycle.states)]
                nodes[current] = _CycleNode(following, cycle, phase)
            prefix = tuple(path[:split])
        else:
            split, prefix = len(path), tuple(path)
        join = child = nodes[state]
        following = state
        # One immutable path segment is shared by every newly populated prefix.
        for offset in reversed(range(split)):
            child = _Node(following, child.distance+1, child.cycle, child.phase, prefix, offset, join)
            following = prefix[offset]
            nodes[following] = child
        if (journal := self.pool._journal) is not None:
            journal.paths(self, path, new_cycle, prefix)
        return child

    def _ancestor_tests(self, variable):
        """Return ancestor masks in time order, or an empty tuple on decline."""
        if self.width > 256:
            return ()
        cached = self._ancestors
        if cached is None:
            if self.width > 64 and sum(column.bit_count() for column in self.columns) > 4096:
                self._ancestors = ()
                return ()
            rows = [0]*self.width
            for i, column in enumerate(self.columns):
                while column:
                    low = column & -column
                    rows[low.bit_length()-1] |= 1 << i
                    column ^= low
            cached = self._ancestors = tuple(rows), {}
            if (journal := self.pool._journal) is not None:
                from d0_journal import runtime_bytes
                journal.retained += runtime_bytes(cached)
        if not cached:
            return ()
        rows, readers = cached
        tests = readers.get(variable)
        if tests is None:
            start = current = 1 << variable
            history = []
            for _ in range(min(64, 2*self.width)):
                following = _next_support(rows, current)
                # Inclusion is preserved by the Boolean map. Every later
                # ancestor set contains a set in this earlier prefix.
                dominated = False
                if not start & following:
                    for old in history:
                        if old & following == old:
                            dominated = True
                            break
                if start & following or dominated:
                    tests = tuple(history)
                    break
                history.append(following)
                if not following:
                    tests = tuple(history)
                    break
                # Long multi-source prefixes can have large cyclic periods.
                # Keep the proof work small before returning to the graph.
                if len(history) >= 8 and following.bit_count() > 2:
                    tests = ()
                    break
                current = following
            else:
                tests = ()
            readers[variable] = tests
            if (journal := self.pool._journal) is not None:
                from d0_journal import runtime_bytes
                journal.retained += 32 + (runtime_bytes(tests, rows) if tests else 0)
        return tests

    @staticmethod
    def _read_ancestors(tests, mask):
        for elapsed, ancestors in enumerate(tests, 1):
            if not ancestors & mask:
                return elapsed
        return None

    def _cycle_zero(self, node, variable, bit):
        if node.distance:
            return self
        cycle, phase = node.cycle, node.phase
        known = self._cycle_zeros
        if known is None:
            rows = None
        elif known.primary is cycle:
            rows = known.rows
        else:
            rows = known.others.get(cycle.states[0]) if known.others is not None else None
        packed = rows.get(variable) if rows is not None else None
        if packed is None:
            states = cycle.states
            period = len(states)
            if period < 512:
                return self
            used = getattr(self.pool, '_cycle_zero_bytes', 0)
            charge = 320+2*period
            if rows is None:
                charge += 256  # A new reader table also owns its dictionary.
            if charge > (32 << 10)-used:
                return self
            # A zero close to this phase is cheaper to learn as a path.
            end = phase+period//16
            for offset in range(phase+1, end+1):
                if not states[offset % period] & bit:
                    return self
            from array import array
            from sys import getsizeof
            following = last = -1
            for offset in range(period-1, -1, -1):
                if not states[offset] & bit:
                    if last < 0:
                        last = offset
                    elif packed is None:
                        packed = array('H', (0,))*period
                        for between in range(offset+1, last):
                            packed[between] = last-between
                    following = offset
                if packed is not None:
                    packed[offset] = following-offset
            if packed is None:
                # An empty or single-zero cycle is described by one phase.
                packed = last
                charge -= 2*period
            else:
                distance = following+1
                for offset in range(period-1, last, -1):
                    packed[offset] = distance
                    distance += 1
            added = 0
            if known is None:
                known = self._cycle_zeros = _CycleZeros(cycle)
                rows = known.rows
                added = getsizeof(known)+getsizeof(rows)
            elif rows is None:
                if known.others is None:
                    known.others = {}
                    added = getsizeof(known.others)
                before = getsizeof(known.others)
                rows = known.others[states[0]] = {}
                added += getsizeof(known.others)-before+getsizeof(rows)
            before = getsizeof(rows)
            rows[variable] = packed
            self.pool._cycle_zero_bytes = used+charge
            if (journal := self.pool._journal) is not None:
                storage = getsizeof(packed) if type(packed) is not int or packed > 256 else 0
                journal.retained += (added+getsizeof(rows)-before+storage
                                     + (getsizeof(variable) if variable > 256 else 0)
                                     + (getsizeof(charge) if not used else 0))
        if type(packed) is int:
            date = None if packed < 0 else packed-phase
            if date is not None and date < 0:
                date += len(cycle.states)
        else:
            # Zero in a distance row means NEVER for a positive entry mask.
            date = packed[phase] or None
        known.observer, known.date = variable, date
        known.mask = cycle.states[phase]
        return date

    def first_zero(self, mask, variable):
        if type(mask) is not int or mask < 0:
            mask = _natural(mask, "mask")
        if mask.bit_length() > self.width:
            raise ValueError("mask outside matrix")
        if type(variable) is not int or variable < 0:
            variable = _natural(variable, "variable")
        if variable >= self.width:
            raise ValueError("variable outside matrix")
        bit = 1 << variable
        if not mask & bit:
            return 0
        if self.zeros:
            known = self.zeros.get((mask, variable), self)
            if known is not self:
                columns = self.columns
                if columns[variable] & bit if columns else self._never_zero(variable):
                    return None
                return known
        derived = self._cycle_zeros
        resident = None
        if derived is not None:
            # An admitted row certifies the entire cycle. Only misses need
            # the structural test again, and legacy dates keep precedence.
            if derived.mask == mask and derived.observer == variable:
                return derived.date
            resident = self.nodes.get(mask)
            if resident is not None and not resident.distance and resident.cycle is derived.primary:
                packed = derived.rows.get(variable)
                if packed is not None:
                    phase = resident.phase
                    if type(packed) is int:
                        date = None if packed < 0 else packed-phase
                        if date is not None and date < 0:
                            date += len(derived.primary.states)
                    else:
                        date = packed[phase] or None
                    derived.mask = derived.primary.states[phase]
                    derived.observer, derived.date = variable, date
                    return date
        columns = self.columns
        if columns[variable] & bit if columns else self._never_zero(variable):
            return None
        if derived is None and len(self.nodes) >= 512:
            resident = self.nodes.get(mask)
        if resident is not None:
            date = self._cycle_zero(resident, variable, bit)
            if date is not self:
                return date
        if columns and resident is None and (not self.nodes or mask not in self.nodes):
            cached = self._ancestors
            tests = cached[1].get(variable) if cached else None
            if tests is None:
                tests = self._ancestor_tests(variable)
            if tests:
                # Most D0 readers settle after their first ancestor row.
                if not mask & tests[0]:
                    return 1
                if len(tests) == 1:
                    return None
                return self._read_ancestors(tests, mask)
        return self._walk_first_zero(mask, variable, bit, resident)

    def _resident_first_zero(self, mask, variable, node):
        """Exact date for a checked input after the structural positivity test."""
        known = self.zeros.get((mask, variable), self) if self.zeros else self
        if node is None and known is self:
            return self
        bit = 1 << variable
        if not mask & bit:
            return 0
        if known is not self:
            return known
        derived = self._cycle_zeros
        if derived is not None and derived.mask == mask and derived.observer == variable:
            return derived.date
        date = self._cycle_zero(node, variable, bit)
        return self._walk_first_zero(mask, variable, bit, node) if date is self else date

    def _walk_first_zero(self, mask, variable, bit, node):
        if node is None:
            node = self._populate(mask)
        else:
            self.pool._stats["trajectory_hits"] += 1
        path, state, answer = [], mask, None
        zeros, nodes = self.zeros, self.nodes
        for _ in range(node.distance+len(node.cycle.states)):
            if not state & bit:
                answer = 0
                break
            known = zeros.get((state, variable), self)
            if known is not self:
                answer = known
                break
            path.append(state)
            state = nodes[state].successor
        for current in reversed(path):
            answer = None if answer is None else answer+1
            zeros[current, variable] = answer
        if (journal := self.pool._journal) is not None:
            journal.zeros(self, path, variable)
        return answer


def _rank_one(rows, counts, maximum):
    r = next(i for i, count in enumerate(counts) if count)
    reference = rows[r]
    pivot = next(j for j, value in enumerate(reference) if value)
    for i, count in enumerate(counts):
        if count and (count != counts[r] or not rows[i][pivot]):
            return False
    if counts[r] == 1:
        return True
    value = reference[pivot]
    # A small structural test is cheaper than gcd/division. Normalize only
    # when the estimated row bits justify the extra arithmetic (see A/B).
    probe = maximum.bit_length()*len(counts) > 4096
    for i, row in enumerate(rows):
        if i == r or not counts[i]:
            continue
        other = row[pivot]
        for j, ref in enumerate(reference):
            if j == pivot or not ref:
                continue
            cell = row[j]
            if not cell:
                return False
            if probe:
                if ((value & 65535)*(cell & 65535)-(other & 65535)*(ref & 65535)) & 65535:
                    return False
                if ((value % 65521)*(cell % 65521)-(other % 65521)*(ref % 65521)) % 65521:
                    return False
                divisor = gcd(*reference)
                primitive = []
                for entry in reference:
                    primitive.append(entry//divisor)
                # A rational multiple of a primitive integer vector has
                # integer coordinates only when its scale is an integer.
                for k, candidate in enumerate(rows):
                    if k == r or not counts[k]:
                        continue
                    scale, remainder = divmod(candidate[pivot], primitive[pivot])
                    if remainder:
                        return False
                    for col, entry in enumerate(primitive):
                        if col != pivot and entry and scale*entry != candidate[col]:
                            return False
                return True
            if value*cell != other*ref:
                return False
    return True


class _Matrix:
    __slots__ = ("pool", "array", "size", "maximum", "row_sum_bound", "identity", "small",
                 "is_zero", "is_identity", "diagonal", "live", "powers", "squares", "projections",
                 "live_kernel", "coefficients", "coefficient_squares", "scalar_rows", "gather", "rank_factor",
                 "blob", "binomial", "polynomial", "transient", "direct_rows", "scatter", "_reach",
                 "_total_bits")

    def __init__(self, pool, rows, identity, blob):
        self.pool, self.identity, self.size = pool, identity, len(rows)
        self.blob = blob
        self.array, self.maximum = _freeze(rows, blob)
        self._total_bits = None
        self.row_sum_bound = max(map(sum, rows), default=0)
        self.is_zero = not self.maximum
        self.is_identity = (not self.size or
                            blob[1 if self.size < 128 else (self.size.bit_length()+6)//7] == 1)
        self.diagonal = all(not v or i == j for i, row in enumerate(rows) for j, v in enumerate(row))
        self.small = tuple(v for row in rows for v in row) if self.size <= 2 else ()
        counts = tuple(sum(bool(v) for v in row) for row in rows)
        self.live = tuple(i for i, count in enumerate(counts) if count)
        self.gather = self.size > 2 and max(counts, default=0) <= 1
        self.direct_rows = max(counts, default=0) <= 2
        self.scalar_rows = (tuple(tuple((j, v) for j, v in enumerate(row) if v) for row in rows)
                            if 2 < self.size <= 6 or self.gather or
                            max(counts, default=0) <= 2 and sum(counts) <= self.size else None)
        self.powers, self.squares, self.projections = _EMPTY_MATRIX_CACHE, [self], _EMPTY_MATRIX_CACHE
        self.live_kernel, self.coefficients, self.coefficient_squares = None, _EMPTY_MATRIX_CACHE, ((1, 0),)
        self.rank_factor = None
        if self.size > 2 and not self.diagonal:
            if _rank_one(rows, counts, self.maximum):
                self.rank_factor = sum(rows[i][i] for i in range(self.size))
                # Keep derived readers only for useful rank-one shapes. No new
                # slot or cache lookup is paid by other matrices.
                if self.size >= 5 and not self.gather and (self.size >= 8 or len(self.live) >= 4):
                    readers = getattr(pool, '_rank_readers', None)
                    if readers is None:
                        readers = pool._rank_readers = {}
                    readers[self.identity] = None
        self.binomial = None
        self.polynomial = None
        self.transient = None
        self.scatter = None
        self._reach = None
        if self.size == 3 and all(rows[i][i] == 1 for i in range(3)):
            residual = tuple(tuple(0 if i == j else rows[i][j] for j in range(3)) for i in range(3))
            square = tuple(tuple(sum(residual[i][k]*residual[k][j] for k in range(3))
                                 for j in range(3)) for i in range(3))
            if not any(sum(square[i][k]*residual[k][j] for k in range(3))
                       for i in range(3) for j in range(3)):
                self.binomial = tuple(tuple(tuple((j, v) for j, v in enumerate(row) if v)
                                            for row in matrix) for matrix in (residual, square))
        # Fixed profiles return before the cold path. Other matrices acquire
        # this intrinsic entry only when a power is actually requested; most
        # intermediate result matrices never need their own power dictionary.
        if (self.is_zero or self.is_identity or self.rank_factor == 1 or
                self.diagonal and self.maximum <= 1):
            self.powers = {1: self}
        elif self.size == 2:
            a, b, c, d = self.small
            if a+d == 1 and a*d == b*c:
                self.powers = {1: self}

    def _rank_scale(self, steps):
        if self.rank_factor <= 1:
            return int(self.rank_factor == 1 or steps == 1)
        factor = self.coefficients.get(steps)
        if factor is None:
            if not self.coefficients:
                self.coefficients = {}
            factor = self.coefficients[steps] = _scalar_power(self.rank_factor, steps-1)
            self._learn(3, steps, factor.__sizeof__()+48)
        return check_integer_bits(factor) if _INTEGER_BITS.get() else factor

    def _learn(self, slot, key=None, owned=0):
        if (journal := self.pool._journal) is not None:
            journal.fact(1, self, slot, key, owned)

    def _build_rank_reader(self):
        rows = self.array
        r = next(i for i in range(self.size) if any(rows[i]))
        v = tuple(map(int, rows[r]))
        g = 0
        for c in v:
            g = gcd(g, c)
        v = tuple(c//g for c in v)
        p = next(j for j, c in enumerate(v) if c)
        u = tuple(int(rows[i, p])//v[p] for i in range(self.size))
        return u, tuple((j, c) for j, c in enumerate(v) if c)

    def _build_live_kernel(self):
        return self.pool._matrix(tuple(tuple(int(self.array[i, j]) for j in self.live)
                                       for i in self.live))

    def _prepare_permutation(self):
        if (self.size < 17 or not self.gather or self.is_identity or
                len(self.live) != self.size):
            return None
        if self.scatter is None:
            from d0_hot import Permutation, shared_paths
            predecessor = tuple(row[0][0] for row in self.scalar_rows)
            shared = shared_paths(self.pool, predecessor)
            self.scatter = Permutation(shared[1]) if shared is not None else False
            # Permutation paths are represented by transient/profile records.
            self._learn(99, owned=64)
        return self.scatter or None

    def _permutation_tail(self, steps=None):
        known = self.transient
        if known is not None and known[3] is not None:
            if (known[2] is not None and (steps is None or steps >= known[0]) and
                    known[2]._prepare_permutation() is not None):
                return known
            return None
        if (self.size < 17 or self.maximum != 1 or not self.direct_rows or
                len(self.live) == self.size):
            return None
        from d0_hot import sparse_rows, transient
        plan = transient(self, 4 if steps is None else min(steps, 4))
        if plan is None:
            length, indices, _, _ = self.transient
            if len(indices) < 17 or steps is not None and steps < length:
                return None
            # Prove the permanent block is a permutation before composing a
            # long prefix. The matrix's binary profile makes every term unit.
            live = set(indices)
            rows = sparse_rows(self)
            predecessors = [tuple(j for j, _ in rows[i] if j in live) for i in indices]
            if (any(len(row) != 1 for row in predecessors) or
                    len({row[0] for row in predecessors}) != len(indices) or
                    all(i == row[0] for i, row in zip(indices, predecessors))):
                return None
            plan = transient(self, length)
        if plan is not None and plan[2] is not None and plan[2]._prepare_permutation() is not None:
            return plan
        return None

    def dot(self, values):
        self.pool._stats["matrix_vectors"] += 1
        n = self.size
        if not n or self.is_zero or not any(values):
            return (0,)*n
        if self.is_identity:
            return values
        limit = _INTEGER_BITS.get()
        if limit:
            bound_bits = self.row_sum_bound.bit_length()+max(values).bit_length()
            aggregate = _AGGREGATE_BITS.get()
            if bound_bits > limit or bound_bits*n > aggregate:
                result, remaining = [], aggregate
                for value in self._bounded_rows(values, limit, self._bounded_row_index()):
                    remaining -= value.bit_length() or 1
                    if remaining < 0:
                        raise NumericLimitExceeded()
                    result.append(value)
                return tuple(result)
        if n == 1:
            return (self.small[0]*values[0],)
        if n == 2:
            a, b, c, d = self.small
            x, y = values
            return a*x+b*y, c*x+d*y
        if self.gather:
            result = []
            if self.maximum == 1:
                for row in self.scalar_rows:
                    result.append(values[row[0][0]] if row else 0)
            else:
                for row in self.scalar_rows:
                    result.append(row[0][1]*values[row[0][0]] if row else 0)
            return tuple(result)
        if self.scalar_rows is not None:
            result = []
            if not self.direct_rows:
                for row in self.scalar_rows:
                    total = 0
                    for j, c in row:
                        total += c*values[j]
                    result.append(total)
            else:
                # The immutable direct_rows profile proves length <= 2.
                for row in self.scalar_rows:
                    if not row:
                        result.append(0)
                    elif len(row) == 1:
                        j, c = row[0]
                        result.append(values[j] if c == 1 else c*values[j])
                    else:
                        (j, c), (k, d) = row
                        result.append(c*values[j]+d*values[k])
            return tuple(result)
        maximum = max(values)
        bound = self.row_sum_bound*maximum
        dtype = _dtype(bound)
        # Nonnegative sums bound every product and intermediate partial sum.
        array = self.array.astype(dtype, copy=False)
        vector = np.asarray(values, dtype=dtype)
        if (dtype is object and n <= 64 and self.maximum.bit_length() >= 1024 and
                maximum.bit_length() >= 1024):
            output = _large_matmul(array, vector)
        else:
            output = array @ vector
        return tuple(int(v) for v in output)

    def _bounded_row_index(self, *, packed_sparse=False):
        if self.scalar_rows is not None:
            return self.scalar_rows
        if self.size < 16:
            return None
        if self.direct_rows:
            return _nonzero_rows(self.array)
        if packed_sparse:
            reader = Reader(self.blob)
            reader.u()
            # Large coefficients can make the encoding sparse even for rows
            # with many terms. Cap the density and the temporary index size.
            if reader.u() == 8 and reader.u() <= min(self.size*self.size//4, 4096):
                return _nonzero_rows(self.array)
        return None

    def _bounded_rows(self, values, limit, indexed=None):
        if indexed is not None:
            for row in indexed:
                total = 0
                for column, coefficient in row:
                    value = values[column]
                    if value:
                        check_product_bits(coefficient, value, limit)
                        total += coefficient*value
                        if total.bit_length() > limit:
                            raise NumericLimitExceeded()
                yield total
            return
        for row in self.array:
            total = 0
            for coefficient, value in zip(row, values):
                coefficient = int(coefficient)
                if coefficient and value:
                    check_product_bits(coefficient, value, limit)
                    total += coefficient*value
                    if total.bit_length() > limit:
                        raise NumericLimitExceeded()
            yield total

    def _bounded_product(self, other, limit):
        n = self.size
        output = [[0]*n for _ in range(n)]
        remaining = _AGGREGATE_BITS.get()
        indexed = self._bounded_row_index()
        for column, values in enumerate(other.array.T):
            # Reject a failing first column before expanding a larger index.
            if column == 1 and indexed is None:
                indexed = self._bounded_row_index(packed_sparse=True)
            for row, value in zip(output, self._bounded_rows(tuple(map(int, values)), limit, indexed)):
                remaining -= value.bit_length() or 1
                if remaining < 0:
                    raise NumericLimitExceeded()
                row[column] = value
        return tuple(map(tuple, output))

    def _within_budget(self, limit, width=None):
        cells = self.size*self.size
        total_cells = cells if width is None else width*width
        maximum_bits = self.maximum.bit_length() or 1
        aggregate = _AGGREGATE_BITS.get()-(total_cells-cells)
        if total_cells > MATRIX_CELLS or maximum_bits > limit or cells > aggregate:
            raise NumericLimitExceeded()
        if maximum_bits*cells > aggregate:
            if self._total_bits is None:
                self._total_bits = sum(int(value).bit_length() or 1 for value in self.array.flat)
            if self._total_bits > aggregate:
                raise NumericLimitExceeded()
        return self

    def product(self, other):
        limit = _INTEGER_BITS.get()
        if self.is_identity:
            return other._within_budget(limit) if limit else other
        if other.is_identity:
            return self._within_budget(limit) if limit else self
        n = self.size
        if limit:
            check_matrix_size(n)
        if self.is_zero or other.is_zero:
            return self.pool._matrix(((0,)*n,)*n)
        cache_key = self.identity, other.identity
        known = self.pool._products.get(cache_key)
        if known is not None:
            self.pool._stats["product_hits"] += 1
            return known._within_budget(limit) if limit else known
        self.pool._stats["matrix_products"] += 1
        bound_bits = self.row_sum_bound.bit_length()+other.maximum.bit_length() if limit else 0
        if limit and (bound_bits > limit or bound_bits*n*n > _AGGREGATE_BITS.get()):
            rows = self._bounded_product(other, limit)
        elif n == 1:
            rows = ((self.small[0]*other.small[0],),)
        elif n == 2:
            a, b, c, d = self.small
            e, f, g, h = other.small
            rows = ((a*e+b*g, a*f+b*h), (c*e+d*g, c*f+d*h))
        elif self.gather and other.gather and n == other.size:
            rows = _gather_product(self, other)
        else:
            bound = self.row_sum_bound*other.maximum
            dtype = _dtype(bound)
            rows = _sparse_product(self, other) if dtype is object and n >= 32 and n == other.size else None
            if rows is None:
                left = self.array.astype(dtype, copy=False)
                right = other.array.astype(dtype, copy=False)
                # A loaded GMP backend pays off earlier for dense products.
                # Keep the higher threshold when it would cause a cold import.
                minimum_bits = 384 if n >= 24 and modules.get("gmpy2") is not None else 1024
                if (dtype is object and n <= 64 and self.maximum.bit_length() >= minimum_bits and
                        other.maximum.bit_length() >= minimum_bits):
                    output = _large_matmul(left, right, minimum_bits)
                else:
                    output = left @ right
                rows = tuple(tuple(int(v) for v in row) for row in output)
        result = self.pool._matrix(rows)
        self.pool._products[cache_key] = result
        if (journal := self.pool._journal) is not None:
            journal.product(self, other)
        return result

    def power(self, steps):
        limit = _INTEGER_BITS.get()
        known = self.powers.get(steps)
        if known is not None:
            self.pool._stats["power_hits"] += 1
            return known._within_budget(limit) if limit else known
        if steps and (self.is_zero or self.is_identity or self.rank_factor == 1
                      or (self.diagonal and self.maximum <= 1)
                      or (len(self.squares) > 1 and self.squares[1] is self)):
            self.pool._stats["power_hits"] += 1
            return self._within_budget(limit) if limit else self
        if steps and self.size == 2:
            # Cayley-Hamilton: trace=1, determinant=0 proves A*A=A.
            # This is a profile deduction, not a product to learn again when
            # another backend has used the same exact shortcut.
            a, b, c, d = self.small
            if a+d == 1 and a*d == b*c:
                self.pool._stats["power_hits"] += 1
                return self._within_budget(limit) if limit else self
        if steps == 1:
            self.powers = {1: self}
            self._learn(1, 1, 64)
            self.pool._stats["power_hits"] += 1
            return self._within_budget(limit) if limit else self
        if self.polynomial == (0, 0, 1):
            steps %= 3
        elif (self.rank_factor == 0 and steps >= 2):
            steps = 2
        elif self.polynomial == (0, 0, 0) and steps >= 3:
            steps = 3
        known = self.powers.get(steps)
        if known is not None:
            self.pool._stats["power_hits"] += 1
            return known._within_budget(limit) if limit else known
        self.pool._stats["power_misses"] += 1
        try:
            result = self._power_cold(steps)
        except NumericLimitExceeded:
            if self.size not in (2, 3):
                raise
            from d0_small_power import bounded_nonnegative_power

            result = self.powers[steps] = bounded_nonnegative_power(self, steps)
            self._learn(1, steps, 64)
        return result._within_budget(limit) if limit else result

    def _legacy_ladder(self, profile, steps):
        if self.size == 3 and len(self.coefficient_squares[0]) != 3:
            self.coefficient_squares = [(0, 1, 0)]
            _track_legacy_candidate(self)
            _learn_ladder(self, 4, self.coefficient_squares, 0)
        if steps >= 4096:
            _share_legacy(self, profile, steps)
        if type(self.coefficient_squares) is tuple:
            self.coefficient_squares = list(self.coefficient_squares)
        return self.coefficient_squares

    def _fibonacci_legacy(self, profile, modulus, steps, reverse=False):
        ladder = self._legacy_ladder(profile, steps)
        before = len(ladder)
        try:
            return _fibonacci_coefficients(modulus, steps, ladder, reverse)
        finally:
            _learn_ladder(self, 4, ladder, before)

    def _power_cold(self, steps):
        limit = _INTEGER_BITS.get()
        if not self.powers:
            self.powers = {1: self}
        if steps == 0:
            result = self.pool._identity(self.size)
        elif self.is_zero or self.is_identity:
            result = self
        elif self.diagonal:
            rows = tuple(tuple(_scalar_power(int(self.array[i, i]), steps) if i == j else 0
                               for j in range(self.size)) for i in range(self.size))
            result = self.pool._matrix(rows)
        elif self.rank_factor is not None:
            factor = self._rank_scale(steps)
            result = self if factor == 1 else self.pool._matrix(
                tuple(tuple(int(v)*factor for v in row) for row in self.array))
        elif (self.size == 2 and self.small[0] == self.small[3] and
              (not self.small[1] or not self.small[2])):
            root, b, c, _ = self.small
            factor = _scalar_power(root, steps-1)
            diagonal = root*factor
            result = self.pool._matrix(((diagonal, factor*(steps*b)),
                                        (factor*(steps*c), diagonal)))
        elif self.size == 2 and not self.small[0] and not self.small[3]:
            _, b, c, _ = self.small
            factor = _scalar_power(b*c, steps//2)
            result = (self.pool._matrix(((0, b*factor), (c*factor, 0))) if steps & 1
                      else self.pool._matrix(((factor, 0), (0, factor))))
        elif self.size == 2 and self.small in ((1, 1, 1, 0), (0, 1, 1, 1)):
            # For natural 2x2 matrices, trace=1 and determinant=-1 leave
            # precisely these two Fibonacci orientations.
            u, v = self._fibonacci_legacy((2, 1, -1), (1, 1), steps, True)
            a, b, c, d = self.small
            result = self.pool._matrix(((u*a+v, u*b), (u*c, u*d+v)))
        elif self.size == 3:
            # Cayley-Hamilton: x^3 = trace*x^2 - minors*x + determinant.
            # Keep three signed coefficients instead of squaring 3x3 arrays.
            if self.polynomial is None:
                a, b, c, d, e, f, g, h, i = map(int, self.array.flat)
                self.polynomial = (a+e+i, a*e+a*i+e*i-b*d-c*g-f*h,
                    a*(e*i-f*h)-b*(d*i-f*g)+c*(d*h-e*g))
            trace, minors, determinant = self.polynomial
            if self.polynomial == (0, 0, 1):
                steps %= 3
                if steps < 2:
                    result = self if steps else self.pool._identity(3)
                    self.powers[steps] = result
                    self._learn(1, steps, 64)
                    return result
            if len(self.squares) == 1:
                self.squares.append(self.product(self))
                self._learn(2, 1, 8)
            square = self.squares[1]
            if square is self:
                result = self
            elif square.is_identity:
                result = self if steps & 1 else square
            elif steps == 2:
                result = square
            else:
                if (trace, minors, determinant) == (3, 3, 1):
                    pairs = steps*(steps-1)//2
                    coefficients = 1-steps+pairs, steps-2*pairs, pairs
                elif (trace >= 6 and not trace % 3 and
                      minors == 3*(root := trace//3)**2 and determinant == root**3):
                    # (A-root*I)^3=0.  Powers of two need only a shift;
                    # other roots retain the same shared signed scalar rows.
                    if not root & (root-1):
                        factor = _scalar_power(root, steps-2)
                        pairs = steps*(steps-1)//2
                        coefficients = ((1-steps+pairs)*root*root*factor,
                                        (steps-2*pairs)*root*factor, pairs*factor)
                    else:
                        ladder = self._legacy_ladder((3, trace, minors, determinant), steps)
                        before = len(ladder)
                        try:
                            coefficients = _jordan3_coefficients(root, steps, ladder)
                        finally:
                            _learn_ladder(self, 4, ladder, before)
                elif (trace, minors, determinant) == (0, 0, 0):
                    steps = 3
                    coefficients = 0, 0, 0
                elif (trace, minors, determinant) == (0, 0, 1):
                    steps %= 3
                    coefficients = tuple(int(j == steps) for j in range(3))
                elif (steps >= 64 and (steps >= 1024 or trace > 256) and
                      minors == trace-2 and determinant == 1-trace):
                    coefficients = self._fibonacci_legacy((3, trace, minors, determinant),
                                                           (determinant, -minors, trace), steps)
                else:
                    def multiply(left, right):
                        x, y, z = left
                        u, v, w = right
                        if (x.bit_length() > 1024 and y.bit_length() > 1024 and
                            z.bit_length() > 1024 and u.bit_length() > 1024 and
                            v.bit_length() > 1024 and w.bit_length() > 1024):
                            first, linear, middle, third, fourth = _cubic_convolution(left, right)
                            third += trace*fourth
                            return (first+determinant*third,
                                    linear+determinant*fourth-minors*third,
                                    middle-minors*fourth+trace*third)
                        fourth = z*w
                        third = y*w+z*v+trace*fourth
                        return (x*u+determinant*third,
                                x*v+y*u+determinant*fourth-minors*third,
                                x*w+y*v+z*u-minors*fourth+trace*third)
                    def square_coefficients(value):
                        x, y, z = value
                        if (x.bit_length() > 4096 and y.bit_length() > 4096 and
                            z.bit_length() > 4096):
                            first, linear, middle, third, fourth = _cubic_convolution(value)
                            third += trace*fourth
                            return (first+determinant*third,
                                    linear+determinant*fourth-minors*third,
                                    middle-minors*fourth+trace*third)
                        fourth = z*z
                        third = 2*y*z+trace*fourth
                        return (x*x+determinant*third,
                                2*x*y+determinant*fourth-minors*third,
                                2*x*z+y*y-minors*fourth+trace*third)
                    ladder = self._legacy_ladder((3, trace, minors, determinant), steps)
                    before = len(ladder)
                    coefficients, bit, remaining = None, 0, steps
                    try:
                        while remaining:
                            if bit == len(ladder):
                                last_row = check_integer_row(ladder[-1]) if limit else ladder[-1]
                                next_row = square_coefficients(last_row)
                                ladder.append(check_integer_row(next_row) if limit else next_row)
                            if remaining & 1:
                                row = check_integer_row(ladder[bit]) if limit else ladder[bit]
                                coefficients = row if coefficients is None else multiply(coefficients, row)
                                if limit:
                                    check_integer_row(coefficients)
                            bit, remaining = bit+1, remaining >> 1
                    finally:
                        _learn_ladder(self, 4, ladder, before)
                constant, linear, quadratic = coefficients
                result = self.pool._matrix(tuple(tuple(
                    (constant if row == column else 0)
                    + linear*int(self.array[row, column])
                    + quadratic*int(square.array[row, column])
                    for column in range(3)) for row in range(3)))
        elif (4 <= self.size <= 16 and steps >= 64 and
              (result := _functional_power(self, steps)) is not None):
            pass
        elif (5 <= self.size <= 64 and steps >= 1 << 64 and
              (result := self._binomial_power(steps)) is not None):
            pass
        elif _small_power_selected(self, steps):
            try:
                result = self._compact_power(steps)
            except NumericLimitExceeded:
                from d0_small_power import bounded_nonnegative_power
                result = bounded_nonnegative_power(self, steps)
        else:
            result, bit, remaining = None, 0, steps
            while remaining:
                if bit == len(self.squares):
                    squared = self.squares[-1].product(self.squares[-1])
                    self.squares.append(squared)
                    self._learn(2, bit, 8)
                    if squared is self.squares[-2]:
                        if remaining:
                            result = squared if result is None else result.product(squared)
                        break
                if remaining & 1:
                    square = self.squares[bit]
                    if limit:
                        square._within_budget(limit)
                    result = square if result is None else result.product(square)
                bit += 1
                remaining >>= 1
        self.powers[steps] = result
        self._learn(1, steps, 64)
        return result

    def _compact_power(self, steps):
        if len(self.squares) == 1:
            self.squares.append(self.product(self))
            self._learn(2, 1, 8)
        square = self.squares[1]
        if square is self or square.is_identity and steps & 1:
            return self
        if square.is_identity or square.is_zero:
            return square
        plans = getattr(self.pool, '_small_powers', None)
        if plans is None:
            plans = self.pool._small_powers = {}
        plan = plans.get(self.identity)
        if plan is None:
            from d0_small_power import Plan, share
            plan = plans[self.identity] = Plan(self)
            share(plan)
            self._learn(141, owned=128+8*(len(plan.basis)+len(plan.modulus)))
        return plan.power(steps)

    def _binomial_power(self, steps):
        binomial = self.binomial
        if binomial is None:
            binomial = self.binomial = _Binomial.cook(self)
            if binomial and (journal := self.pool._journal) is not None:
                from d0_journal import runtime_bytes
                rows = self.scalar_rows
                shared = (pair for row in rows for pair in row) if rows is not None else ()
                journal.retained += runtime_bytes(binomial, shared)
        if binomial:
            return binomial.power(self, steps)
        return None

    def project(self, values):
        mask = 0
        for i, value in enumerate(values):
            if value:
                mask |= 1 << i
        known = self.projections.get(mask)
        if known is None:
            key, reached = self._reach_key(mask)
            known = self.projections.get(key) if key != mask else None
            if known is None:
                indices = tuple(i for i in range(self.size) if reached & (1 << i))
                if len(indices) == self.size:
                    matrix = self
                else:
                    array = self.array
                    matrix = self.pool._matrix(tuple(tuple(int(array[i, j]) for j in indices)
                                                     for i in indices))
                if not self.projections:
                    self.projections = {}
                known = self.projections[key] = indices, matrix
                self._learn(32, key, 96+8*len(indices))
        indices, matrix = known
        selected = tuple(values) if matrix is self else tuple(map(values.__getitem__, indices))
        return indices, matrix, selected

    def _reach_key(self, mask):
        if not mask:
            return 0, 0
        routes = self._reach
        if routes is None:
            routes = _column_masks(self)
            if 4 <= self.size <= 128:
                # Collapse inputs in the same strongly connected component
                # only when a few groups make the hot lookup cheaper.
                closures = [column | 1 << i for i, column in enumerate(routes)]
                for k, closure in enumerate(closures):
                    bit = 1 << k
                    for j, found in enumerate(closures):
                        if found & bit:
                            closures[j] = found | closure
                groups = {}
                for i, closure in enumerate(closures):
                    groups[closure] = groups.get(closure, 0) | 1 << i
                if len(groups) == 1:
                    routes = closures[0]
                elif self.size >= 6 and len(groups) <= 4:
                    routes = tuple(groups.items())
            self._reach = routes
        if type(routes) is int:
            return routes, routes
        if type(routes[0]) is tuple:
            reached = 0
            for following, members in routes:
                if mask & members:
                    reached |= following
            return reached, reached
        reached, frontier = mask, mask
        while frontier:
            low = frontier & -frontier
            extra = routes[low.bit_length()-1] & ~reached
            reached |= extra
            frontier = (frontier ^ low) | extra
        return mask, reached

    def apply(self, values, steps):
        if not steps or self.is_identity:
            return values
        if self.is_zero or not any(values):
            return (0,)*self.size
        limit = _INTEGER_BITS.get()
        if type(binomial := self.binomial) is tuple:
            rows, square = binomial
            if limit:
                from d0_hot import row_dot

                first = tuple(row_dot(row, values) for row in rows)
                if not any(first):
                    return values
                second = tuple(row_dot(row, values) for row in square) if steps > 1 else ()
                pairs = bounded_binomial(steps, 2, limit) if any(second) else 0
                output = [check_integer_bits(value+bounded_product(steps, delta, limit))
                          for value, delta in zip(values, first)]
                if pairs:
                    for i, quadratic in enumerate(second):
                        output[i] = check_integer_bits(output[i]+bounded_product(pairs, quadratic, limit))
                return check_state_bits(tuple(output))
            first = []
            for row in rows:
                total = 0
                for j, c in row:
                    total += c*values[j]
                first.append(total)
            first = tuple(first)
            if not any(first):
                return values
            second = []
            for row in square:
                total = 0
                for j, c in row:
                    total += c*values[j]
                second.append(total)
            second = tuple(second)
            if not any(second):
                result = []
                for value, delta in zip(values, first):
                    result.append(value+steps*delta)
                return tuple(result)
            pairs = steps*(steps-1)//2
            result = []
            for value, delta, quadratic in zip(values, first, second):
                result.append(value+steps*delta+pairs*quadratic)
            return tuple(result)
        if self.diagonal:
            if self.size == 1:
                factor = self.coefficients.get(steps)
                if factor is None:
                    if not self.coefficients:
                        self.coefficients = {}
                    factor = self.coefficients[steps] = _scalar_power(self.small[0], steps)
                    self._learn(3, steps, factor.__sizeof__()+48)
                if limit:
                    check_product_bits(values[0], factor, limit)
                    return (check_integer_bits(values[0]*factor),)
                return (values[0]*factor,)
            factors = self.coefficients.get(steps)
            if factors is None:
                if not self.coefficients:
                    self.coefficients = {}
                factors = self.coefficients[steps] = [None]*self.size
            result = []
            for i, value in enumerate(values):
                if value:
                    if factors[i] is None:
                        factors[i] = _scalar_power(int(self.array[i, i]), steps)
                        self._learn(3, steps, factors[i].__sizeof__()+8)
                    if limit:
                        check_product_bits(value, factors[i], limit)
                    product = value*factors[i]
                    result.append(check_integer_bits(product) if limit else product)
                else:
                    result.append(0)
            return tuple(result)
        if steps == 1:
            return self.dot(values)
        if self.size >= 17 and self.maximum == 1:
            permutation = self._prepare_permutation()
            if permutation is not None:
                return permutation.apply(values, steps)
        known = self.transient
        if known is not None and known[3] is not None and steps >= known[0]:
            from d0_hot import apply_transient
            return apply_transient(self, values, steps, known)
        if self.scatter and known is not None and steps < known[0]:
            return self.scatter.apply(values, steps)
        if self.rank_factor is not None:
            if not self.rank_factor:
                return (0,)*self.size
            readers = getattr(self.pool, '_rank_readers', ())
            if self.identity in readers:
                reader = readers[self.identity]
                if reader is None:
                    reader = readers[self.identity] = self._build_rank_reader()
                u, row = reader
                self.pool._stats['matrix_vectors'] += 1
                scalar = 0
                for j, c in row:
                    if limit:
                        check_product_bits(c, values[j], limit)
                    scalar += values[j] if c == 1 else c*values[j]
                    if limit and scalar.bit_length() > limit:
                        raise NumericLimitExceeded()
                if not scalar:
                    return (0,)*self.size
                scale = self._rank_scale(steps)
                if limit:
                    check_product_bits(scalar, scale, limit)
                scalar *= scale
                result = []
                for c in u:
                    if limit:
                        check_product_bits(c, scalar, limit)
                    value = scalar if c == 1 else c*scalar
                    if limit and value.bit_length() > limit:
                        raise NumericLimitExceeded()
                    result.append(value)
                return check_state_bits(tuple(result))
            first = self.dot(values)
            if not any(first):
                return first
            factor = self._rank_scale(steps)
            if factor == 1:
                return first
            result = []
            for value in first:
                if limit:
                    check_product_bits(value, factor, limit)
                product = value*factor
                if limit and product.bit_length() > limit:
                    raise NumericLimitExceeded()
                result.append(product)
            return check_state_bits(tuple(result))
        try:
            first = self.dot(values)
        except NumericLimitExceeded:
            if self.size not in (2, 3):
                raise
            from d0_small_power import bounded_nonnegative_apply

            return bounded_nonnegative_apply(self, values, steps)
        if first == values or not any(first):
            return first
        # Every PID has a zero last-source row. After the first pass that
        # coordinate is gone; <=2 live rows reduce to a scalar or 2x2 kernel.
        if len(self.live) < self.size:
            from d0_hot import transient, apply_transient
            plan = transient(self, steps)
            if plan is not None:
                return apply_transient(self, values, steps, plan)
            if self.size >= 8:
                if self.scatter is None:
                    from d0_hot import scatter
                    self.scatter = scatter(self)
                    self._learn(99, owned=64)
                if self.scatter is not False:
                    return self.scatter.apply(values, steps)
            small = self.live_kernel
            if small is None:
                small = self.live_kernel = self._build_live_kernel()
                self._learn(8)
            applied = small.apply(tuple(map(first.__getitem__, self.live)), steps-1)
            result = [0]*self.size
            for i, value in zip(self.live, applied):
                result[i] = value
            return tuple(result)
        # Do not build powers for unreachable coordinates (which may grow
        # enormously even though their contribution to this input is zero).
        if not all(values):
            indices, matrix, selected = self.project(values)
            if matrix is not self:
                applied = matrix.apply(selected, steps)
                result = [0]*self.size
                for i, value in zip(indices, applied):
                    result[i] = value
                return tuple(result)
        if self.size == 2 or (self.size == 3 and limit):
            try:
                if self.size == 2:
                    return self._apply_pair(values, first, steps, limit)
                return self.power(steps).dot(values)
            except NumericLimitExceeded:
                from d0_small_power import bounded_nonnegative_apply

                return bounded_nonnegative_apply(self, values, steps)
        return self.power(steps).dot(values)

    def _apply_pair(self, values, first, steps, limit):
        a, b, c, d = self.small
        trace, determinant = a+d, a*d-b*c
        if trace == 2 and determinant == 1:
            # (A-I)^2=0: no exponent-specific cache entry is needed.
            result = values[0]+steps*(first[0]-values[0]), values[1]+steps*(first[1]-values[1])
            return check_integer_row(result) if limit else result
        if trace == 0 and determinant == -1:
            return first if steps & 1 else values
        if not determinant and trace <= 1:
            return first if trace else (0, 0)
        pair = self.coefficients.get(steps)
        if pair is None:
            if not determinant:
                pair = (_scalar_power(trace, steps-1), 0)
            elif a == d and (not b or not c):
                factor = _scalar_power(a, steps-1)
                pair = steps*factor, (1-steps)*a*factor
            elif not trace:
                factor = _scalar_power(-determinant, steps//2)
                pair = (factor, 0) if steps & 1 else (0, factor)
            elif trace == 1 and determinant == -1:
                pair = self._fibonacci_legacy((2, trace, determinant), (1, 1), steps, True)
            else:
                # Cayley-Hamilton: A^t = u*A+v*I. Cache both the
                # coefficient squares and completed exponents.
                ladder = self._legacy_ladder((2, trace, determinant), steps)
                before = len(ladder)
                u, v, bit, remaining = 0, 1, 0, steps
                try:
                    while remaining:
                        if bit == len(ladder):
                            p, q = check_integer_row(ladder[-1]) if limit else ladder[-1]
                            pp = p*p
                            next_row = (pp*trace+2*p*q, q*q-pp*determinant)
                            ladder.append(check_integer_row(next_row) if limit else next_row)
                        if remaining & 1:
                            p, q = check_integer_row(ladder[bit]) if limit else ladder[bit]
                            up = u*p
                            u, v = up*trace+u*q+v*p, v*q-up*determinant
                            if limit:
                                check_integer_row((u, v))
                        bit += 1
                        remaining >>= 1
                finally:
                    _learn_ladder(self, 4, ladder, before)
                pair = u, v
            if not self.coefficients:
                self.coefficients = {}
            self.coefficients[steps] = check_integer_row(pair) if limit else pair
            self._learn(3, steps, 88+sum(v.__sizeof__() for v in pair))
        u, v = check_integer_row(pair) if limit else pair
        result = u*first[0]+v*values[0], u*first[1]+v*values[1]
        return check_integer_row(result) if limit else result


@dataclass(frozen=True, slots=True)
class Evaluation:
    values: tuple
    steps: int
    first_zero: object
    terminated: bool


class Universe:
    """Numeric views belong to a matrix; graph data belongs to its support."""
    __slots__ = ("program", "trajectory")

    def __init__(self, program, mask):
        self.program, self.trajectory = program, program.trajectory(mask)

    @property
    def initial_matrix(self):
        return self.program.power(len(self.trajectory.prefix))

    @property
    def cycle_matrix(self):
        return self.program.power(len(self.trajectory.cycle))


class D0:
    __slots__ = ("pool", "kernel", "support", "width", "active", "pid", "_active_identity")

    def __init__(self, pool, kernel, support, width, active, pid=None):
        self.pool, self.kernel, self.support = pool, kernel, support
        self.width, self.active, self.pid = width, active, pid
        self._active_identity = active == tuple(range(width))
        if kernel.size >= 17:
            kernel._prepare_permutation()

    @property
    def matrix_id(self):
        return self.kernel.identity

    @property
    def support_id(self):
        return self.support.identity

    @property
    def matrix(self):
        if limit := _INTEGER_BITS.get():
            self.kernel._within_budget(limit, self.width)
        if self._active_identity:
            return _public(self.kernel.array)
        check_matrix_size(self.width)
        rows = [[0]*self.width for _ in range(self.width)]
        for local_i, i in enumerate(self.active):
            for local_j, j in enumerate(self.active):
                rows[i][j] = int(self.kernel.array[local_i, local_j])
        return _public(_freeze(rows)[0])

    def trajectory(self, mask):
        return self.support.trajectory(mask)

    def universe(self, mask):
        return Universe(self, mask)

    def mask_after(self, mask, steps):
        mask, steps = self.support._mask(mask), _natural(steps, 'steps')
        if not steps:
            return mask
        permutation = self.kernel.scatter
        if permutation and len(self.kernel.live) == self.kernel.size:
            values = tuple(int(bool(mask & (1 << v))) for v in self.active)
            output = permutation.apply(values, steps)
            return sum(1 << v for v, value in zip(self.active, output) if value)
        if self.kernel.size >= 17:
            if steps <= self.kernel.size and mask not in self.support.nodes:
                for _ in range(steps):
                    following = _next_support(self.support.columns, mask)
                    if following == mask:
                        break
                    mask = following
                return mask
            tail = self.kernel._permutation_tail(steps)
            if tail is not None:
                length, indices, kernel, _ = tail
                for _ in range(length):
                    mask = _next_support(self.support.columns, mask)
                coordinates = tuple(self.active[i] for i in indices)
                values = tuple(int(bool(mask & (1 << v))) for v in coordinates)
                output = kernel.scatter.apply(values, steps-length)
                return sum(1 << v for v, value in zip(coordinates, output) if value)
        return self.trajectory(mask).mask_after(steps)

    def first_zero(self, mask, variable):
        permutation = self.kernel.scatter
        if permutation and len(self.kernel.live) == self.kernel.size:
            mask, variable = self.support._mask(mask), _natural(variable, 'variable')
            if variable >= self.width:
                raise ValueError('variable outside matrix')
            if not mask & (1 << variable):
                return 0
            if self._active_identity:
                return permutation.first_zero(mask, variable)
            try:
                local = self.active.index(variable)
            except ValueError:
                return 1
            selected = sum(1 << i for i, v in enumerate(self.active) if mask & (1 << v))
            return permutation.first_zero(selected, local)
        if self.kernel.size >= 17:
            mask, variable = self.support._mask(mask), _natural(variable, 'variable')
            if variable >= self.width:
                raise ValueError('variable outside matrix')
            if not mask & (1 << variable):
                return 0
            tail = self.kernel._permutation_tail()
            if tail is not None:
                length, indices, kernel, _ = tail
                for elapsed in range(1, length+1):
                    mask = _next_support(self.support.columns, mask)
                    if not mask & (1 << variable):
                        return elapsed
                coordinates = tuple(self.active[i] for i in indices)
                local = coordinates.index(variable)
                selected = sum(1 << i for i, v in enumerate(coordinates) if mask & (1 << v))
                date = kernel.scatter.first_zero(selected, local)
                return None if date is None else date+length
        return self.support.first_zero(mask, variable)

    def apply(self, values, steps=1):
        steps, values = _natural(steps, "steps"), _vector(values, self.width)
        if not steps:
            return values
        return check_state_bits(self._apply(values, steps))

    def _apply(self, values, steps, mask=None):
        if not steps:
            return values
        compact = self.kernel.scatter and len(self.kernel.live) == self.kernel.size
        if self.kernel.size >= 17:
            compact = (compact or steps <= self.kernel.size or
                       self.kernel._permutation_tail(steps) is not None)
        if not compact:
            if mask is None:
                mask = 0
                for i, value in enumerate(values):
                    if value:
                        mask |= 1 << i
            self.support._populate(mask)
        selected = values if self._active_identity else tuple(map(values.__getitem__, self.active))
        result = self.kernel.apply(selected, steps)
        if self._active_identity:
            return result
        output = [0]*self.width
        for i, v in zip(self.active, result):
            output[i] = v
        return tuple(output)

    def power(self, steps):
        steps = _natural(steps, "steps")
        if not steps:
            check_matrix_size(self.width)
            return _public(self.pool._identity(self.width).array)
        result = self.kernel.power(steps)
        if self._active_identity:
            return _public(result.array)
        if limit := _INTEGER_BITS.get():
            result._within_budget(limit, self.width)
        check_matrix_size(self.width)
        full = [[0]*self.width for _ in range(self.width)]
        for i, original_i in enumerate(self.active):
            for j, original_j in enumerate(self.active):
                full[original_i][original_j] = int(result.array[i, j])
        return _public(_freeze(full)[0])

    def matrix_for(self, mask):
        self.support._mask(mask)
        return self.matrix

    def power_for(self, mask, steps):
        self.support._mask(mask)
        return self.power(steps)

    def _evaluate_one_pass(self, values, variable):
        if not values[variable]:
            return Evaluation(values, 0, 0, True)
        mask = sum(1 << i for i, value in enumerate(values) if value)
        output = check_state_bits(self._apply(values, 1, mask))
        if not output[variable]:
            return Evaluation(output, 1, 1, True)
        first = self.first_zero(mask, variable)
        return Evaluation(output, 1, first, False)

    def evaluate(self, values, steps=1, *, stop_variable=None):
        values, steps = _vector(values, self.width), _natural(steps, "steps")
        if steps == 1 and stop_variable is not None:
            variable = _natural(stop_variable, "variable")
            if variable >= self.width:
                raise ValueError("variable outside matrix")
            return self._evaluate_one_pass(values, variable)
        first, mask = None, None
        if stop_variable is not None:
            mask = 0
            for i, value in enumerate(values):
                if value:
                    mask |= 1 << i
            first = self.first_zero(mask, stop_variable)
        actual = steps if first is None else min(steps, first)
        output = check_state_bits(self._apply(values, actual, mask)) if actual else values
        return Evaluation(output, actual, first,
                          stop_variable is not None and first is not None and first <= steps)


class Pool:
    """Explicit lifetime for shared numeric matrices, supports, paths and powers."""
    def __init__(self, path=None):
        self._journal = None
        self._matrices, self._supports, self._programs, self._products = {}, {}, {}, {}
        self._prepared, self._guard_flows = {}, {}
        self._words, self._recipes, self._analyses, self._child_plans = {}, {}, {}, {}
        self._syntax = {}
        self._nonrenewable = {}
        self._finite = {}
        self._finite_delta, self._finite_delta_ops = {}, {}
        self._resources, self._reductions = {}, {}
        self._resource_ops = {}
        self._gather_paths = None
        self._native_reaches, self._native_plans = {}, {}
        self._identities, self._path = {}, path
        self._stats = dict.fromkeys(("successor_computations", "matrix_products", "matrix_vectors",
            "power_hits", "power_misses", "cook_hits", "trajectory_hits", "product_hits"), 0)
        if path is not None:
            from pathlib import Path
            if Path(path).exists():
                self.load(path)

    def _syntax_row(self, row):
        atoms = self._syntax
        known = atoms.get(row)
        if known is not None:
            return known
        source, guards, targets = row
        a = atoms.setdefault(source, source)
        b = atoms.setdefault(guards, guards)
        c = atoms.setdefault(targets, targets)
        normalized = row if a is source and b is guards and c is targets else (a, b, c)
        atoms[normalized] = normalized
        if self._journal is not None:
            self._journal.retained += 96
        return normalized

    def _syntax_program(self, program, *, hierarchy=False):
        row_atom = self._syntax_row
        if hierarchy:
            return tuple((tag, row_atom(row)) if row is not None else (2, None)
                         for tag, row in program)
        return tuple(map(row_atom, program))

    def _retain_flow(self, flow, program=None):
        if program is None:
            program = self._syntax_program(flow.program)
        token = program, flow.width
        if token in self._guard_flows:
            raise ValueError('duplicate guarded program')
        flow.program = program
        self._guard_flows[token] = flow
        if (journal := self._journal) is not None:
            journal.add(5, flow, program.__sizeof__())
        return flow

    def _matrix(self, rows):
        limit = _INTEGER_BITS.get()
        if limit:
            check_matrix_size(len(rows))
            check_matrix_bits(rows, limit)
        key = matrix_pack(rows)
        known = self._matrices.get(key)
        if known is None:
            known = _Matrix(self, rows, len(self._matrices), key)
            self._matrices[key] = known
            if known.size in (2, 3):
                _track_legacy_candidate(known)
            if (journal := self._journal) is not None:
                journal.matrix(known)
        return known

    def _identity(self, width):
        known = self._identities.get(width)
        if known is None:
            check_matrix_size(width)
            known = self._identities[width] = self._matrix(tuple(tuple(int(i == j) for j in range(width)) for i in range(width)))
        return known

    def _matrix_from_blob(self, blob):
        """Validate once, retaining the wire buffer as the dense array backing."""
        known = self._matrices.get(blob)
        if known is None:
            rows = matrix_unpack(blob)
            known = _Matrix(self, rows, len(self._matrices), blob)
            self._matrices[blob] = known
            if known.size in (2, 3):
                _track_legacy_candidate(known)
            if (journal := self._journal) is not None:
                journal.matrix(known)
        return known

    def save(self, path=None):
        """Merge a complete snapshot in SQLite; no database remains open."""
        import d0_sqlite
        path = self._path if path is None else path
        if path is None:
            raise ValueError("a cache path is required")
        return d0_sqlite.save(self, path)

    def load(self, path, *, programs=None, learned=True):
        """Restore all or selected PID namespaces, optionally with structural data only.

        Each request is a PID in the canonical namespace or a (PID, Limits) pair.
        A request absent from the file can be analyzed normally after loading.
        """
        if (self._matrices or self._supports or self._programs or self._products or
                self._guard_flows or self._words or self._recipes or self._analyses or
                self._nonrenewable or self._finite or self._finite_delta or self._finite_delta_ops or
                self._resources or self._reductions or self._resource_ops):
            raise ValueError("load requires an empty Pool")
        import d0_sqlite
        restored = d0_sqlite.load(path, programs=programs, learned=learned)
        # Objects keep their owning Pool; transfer dictionaries, then rebind.
        self.__dict__.update(restored.__dict__)
        self._path = path
        for matrix in self._matrices.values():
            matrix.pool = self
        for support in self._supports.values():
            support.pool = self
        for program in self._programs.values():
            program.pool = self
        for program in self._prepared.values():
            program.pool = self
        for flow in self._guard_flows.values():
            flow.rebind(self)
        for word in self._words.values():
            word.pool = self
            if word.prepared is not None:
                word.prepared.pool = self
        for analysis in self._analyses.values():
            analysis.pool = self
        for plan in getattr(self, '_l0_generic', {}).values():
            plan.pool = self
        for plan in getattr(self, '_extension_plans', {}).values():
            if plan.word._strategy == 'return':
                plan.rebind(self)
        return self

    def flush(self):
        return self.save()

    def close(self):
        if self._path is not None:
            return self.save()

    def __enter__(self):
        return self

    def __exit__(self, exception_type, exception, traceback):
        if exception_type is None:
            self.close()

    def _program(self, rows, pid=None):
        n = len(rows)
        columns = [0]*n
        live = [False]*n
        for i, row in enumerate(rows):
            bit = 1 << i
            for j, coefficient in enumerate(row):
                if coefficient:
                    columns[j] |= bit
                    live[i] = True
        active = tuple(i for i in range(n) if live[i] or columns[i])
        reduced = rows if len(active) == n else tuple(tuple(rows[i][j] for j in active) for i in active)
        return self._prepared_program(reduced, tuple(columns), active, pid)

    def _sparse_program(self, rows, pid):
        columns = [0]*len(rows)
        for i, row in enumerate(rows):
            bit = 1 << i
            for j in row:
                columns[j] |= bit
        active = tuple(i for i, row in enumerate(rows) if row or columns[i])
        check_matrix_size(len(active))
        reduced = tuple(tuple(rows[i].get(j, 0) for j in active) for i in active)
        return self._prepared_program(reduced, tuple(columns), active, pid)

    def _prepared_program(self, reduced, columns, active, pid):
        n = len(columns)
        kernel = self._matrix(reduced)
        support = self._supports.get(columns)
        if support is None:
            support = self._supports[columns] = Support(self, columns, len(self._supports))
            if (journal := self._journal) is not None:
                journal.add(2, support, columns.__sizeof__())
        if pid is not None:
            return D0(self, kernel, support, n, active, pid)
        key = n, active, kernel.identity, support.identity
        known = self._prepared.get(key)
        if known is None:
            known = self._prepared[key] = D0(self, kernel, support, n, active)
            if (journal := self._journal) is not None:
                journal.add(3, known, active.__sizeof__())
        return known

    def from_matrix(self, matrix):
        rows = tuple(tuple(_natural(v, "coefficient") for v in row) for row in matrix)
        if any(len(row) != len(rows) for row in rows):
            raise ValueError("matrix must be square")
        return self._program(rows)

    def cook(self, pid, limits=None):
        pid = _integer(pid, "pid", 1)
        if limits is None:
            limits = Limits()
        if not isinstance(limits, Limits):
            raise TypeError("limits must be Limits or None")
        key = pid, limits
        known = self._programs.get(key)
        if known is not None:
            self._stats["cook_hits"] += 1
            return known
        if _flat(limits):
            known = self._cook_rows(_decode_flat(pid, limits), pid=pid, decoded=True)
        else:
            known = self._cook_rows(_materialized_events(pid, limits), pid=pid, events=True, decoded=True)
        self._programs[key] = known
        if (journal := self._journal) is not None:
            journal.binding('d0_guard_programs' if hasattr(known, 'flow') else 'd0_programs', key, known)
        return known

    def _cook_rows(self, program, width=None, *, pid=None, events=False, decoded=False):
        """One D0 compiler for decoder events and trusted component words."""
        rows, instructions, first_guard = [], [], None
        for instruction in program:
            if events:
                kind, instruction = instruction
                if kind:
                    raise ValueError("expected L0-D0")
            if len(instruction[0]) != 1:
                raise ValueError("expected L0-D0")
            instructions.append(instruction)
            sources, guards, targets = instruction
            source = sources[0]
            following = (max(source, guards[-1] if guards else 0, targets[-1] if targets else 0)+1
                         if decoded else max((v for group in instruction for v in group), default=-1)+1)
            rows.extend({i: 1} for i in range(len(rows), following))
            if first_guard is None and guards:
                first_guard = len(instructions)-1
            if first_guard is not None:
                continue
            amount, rows[source] = rows[source], {}
            for destination in targets:
                for column, coefficient in amount.items():
                    rows[destination][column] = rows[destination].get(column, 0)+coefficient
        if width is not None:
            if width < len(rows):
                raise ValueError("component exceeds its width")
            rows.extend({i: 1} for i in range(len(rows), width))
        program, width = tuple(instructions), len(rows)
        if first_guard is None:
            known = self._sparse_program(rows, pid)
        else:
            from d0_guarded import Flow, GuardedD0
            flow_key = program, width
            flow = self._guard_flows.get(flow_key)
            if flow is None:
                prefix = first_guard, tuple(tuple(sorted(row.items())) for row in rows)
                make_flow = Flow._from_word if decoded else Flow
                flow = self._retain_flow(make_flow(self, program, width,
                    len(self._guard_flows), prefix))
            known = GuardedD0(self, flow, pid)
            program = flow.program
        # The word index joins future component occurrences to this same data.
        # It is outside the hot PID-cache path and never changes coordinates.
        if decoded:
            from components import _remember_decoded_flat
            _remember_decoded_flat(self, program, width, known)
        else:
            from components import remember_flat
            remember_flat(self, program, width, known)
        return known

    def analyze(self, pid, limits=None):
        """Separate independent writes, retaining unresolved deltas and calls."""
        from components import analyze
        return analyze(self, pid, limits)

    def stats(self):
        generic = tuple(getattr(self, '_l0_generic', {}).values())
        ledger = getattr(self, '_l0_ledger', None)
        return dict(self._stats, matrices=len(self._matrices), supports=len(self._supports),
                    nodes=sum(len(s.nodes) for s in self._supports.values())+
                          sum(len(f.nodes) for f in self._guard_flows.values()),
                    programs=len(self._programs), prepared=len(self._prepared),
                    guarded=len(self._guard_flows), words=len(self._words),
                    recipes=len(self._recipes), analyses=len(self._analyses),
                    child_plans=len(self._child_plans), nonrenewable=len(self._nonrenewable),
                    event_hits=sum(len(p.hits) for p in self._nonrenewable.values()),
                    event_observations=sum(len(p.observations) for p in self._nonrenewable.values()),
                    finite=len(self._finite),
                    finite_hits=sum(len(p.hits) for p in self._finite.values()),
                    finite_observations=sum(len(p.observations) for p in self._finite.values()),
                    finite_links=sum(len(p.links) for p in self._finite.values()),
                    finite_prefixes=sum(len(p.prefixes) for p in self._finite.values()),
                    finite_supplies=sum(len(p.supplies) for p in self._finite.values()),
                    finite_delta=len(self._finite_delta),
                    finite_delta_hits=sum(len(p.hits) for p in self._finite_delta.values()),
                    finite_delta_observations=sum(len(p.observations) for p in self._finite_delta.values()),
                    finite_delta_projections=sum(len(p.projections) for p in self._finite_delta.values()),
                    finite_delta_endpoints=sum(len(p.endpoints) for p in self._finite_delta.values()),
                    finite_delta_operators=len(self._finite_delta_ops),
                    resources=len(self._resources), reductions=len(self._reductions),
                    resource_operators=len(self._resource_ops),
                    resource_edges=sum(len(p.edges) for p in self._resources.values()),
                    resource_blocks=sum(len(p.blocks) for p in self._resources.values()),
                    resource_powers=sum(len(op.squares) for op in self._resource_ops.values()),
                    reduction_modes=sum(len(p.modes) for p in self._reductions.values()),
                    generic_plans=len(generic),
                    generic_nodes=sum(len(getattr(p._store, 'nodes', ())) for p in generic),
                    generic_leaves=sum(len(getattr(p._store, 'leaves', ())) for p in generic),
                    generic_cache_bytes=0 if ledger is None else ledger.bytes,
                    generic_proofs=0 if ledger is None else len(ledger.proofs))


__all__ = ["Pool", "D0", "Trajectory", "Universe", "Evaluation"]


if __name__ == '__main__':
    import sys

    sys.modules['d0'] = sys.modules[__name__]
    from console import main

    raise SystemExit(main())
